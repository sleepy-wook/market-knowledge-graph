"""선택 부품: KIS 잔고 · 체결로 샀다 · 팔았다 자동 기록. 가짜 KIS만 쓴다(실제 호출 없음)."""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from onto import plans
from onto.kis import KisClient, sync

KLAC = 319201
D = Decimal


class FakeKis:
    def __init__(self, held=None, fills=()):
        self.held, self._fills = held or {}, list(fills)

    def holdings(self):
        return self.held

    def fills(self, start, end):
        return [f for f in self._fills if start <= f["date"] <= end]


def fill(day, side, qty, price, ticker="KLAC"):
    return {"date": date(2026, 12, day), "side": side, "ticker": ticker, "qty": D(str(qty)), "price": D(str(price))}


@pytest.fixture
def plan(db):
    db.execute("INSERT INTO company VALUES (%s, 'KLAC', 'KLA CORP')", (KLAC,))
    plans.set_plan(db, KLAC, entry=150, stop=135, target=180, on=date(2026, 12, 3))
    return db


def only(conn, status="all"):
    (p,) = plans.list_plans(conn, status)
    return p


def test_buy_recorded_at_average_fill_price(plan):
    kis = FakeKis({"KLAC": D("150.5")}, [fill(8, "buy", 1, 150), fill(8, "buy", 3, 152), fill(2, "buy", 9, 99)])
    assert sync(plan, kis, date(2026, 12, 9)) == ["KLAC 샀음 151.5 (2026-12-08)"]  # 계획(12-03) 전 체결은 안 봄
    p = only(plan)
    assert (p["status"], p["bought"]) == ("holding", D("151.5"))
    assert p["events"][-1]["note"] == "KIS 자동 기록" and p["events"][-1]["happened"] == date(2026, 12, 8)
    assert sync(plan, kis, date(2026, 12, 10)) == []  # 다시 돌려도 늘지 않음


def test_already_held_before_plan_uses_balance_average(plan):
    assert sync(plan, FakeKis({"KLAC": D("140.25")}), date(2026, 12, 4)) == ["KLAC 샀음 140.25 (2026-12-04)"]
    assert "잔고 평균 매입가" in only(plan)["events"][-1]["note"]


def test_partial_sell_keeps_holding_full_exit_closes(plan):
    buys = [fill(8, "buy", 4, 151)]
    sync(plan, FakeKis({"KLAC": D("151")}, buys), date(2026, 12, 9))
    half = buys + [fill(15, "sell", 2, 170)]
    assert sync(plan, FakeKis({"KLAC": D("151")}, half), date(2026, 12, 16)) == []  # 절반만 팖 → 아직 보유
    out = half + [fill(20, "sell", 2, 186)]
    assert sync(plan, FakeKis({}, out), date(2026, 12, 21)) == ["KLAC 팔았음 178 (2026-12-20)"]
    p = only(plan)
    assert (p["status"], p["closed"], p["sold"], p["return_pct"]) == ("closed", date(2026, 12, 20), D("178"), "17.9")


def test_bought_and_sold_between_runs(plan):
    kis = FakeKis({}, [fill(8, "buy", 2, 151), fill(9, "sell", 2, 140)])
    assert sync(plan, kis, date(2026, 12, 10)) == ["KLAC 샀음 151 → 팔았음 140 (2026-12-09)"]
    assert only(plan)["exit"] == "manual" and only(plan)["return_pct"] == "-7.3"


def test_gone_without_sell_fill_is_reported_not_guessed(plan):
    plans.record_trade(plan, KLAC, "buy", 151, on=date(2026, 12, 8))
    (msg,) = sync(plan, FakeKis({}), date(2026, 12, 21))
    assert "못 찾음" in msg and only(plan)["status"] == "holding"


def test_no_plan_no_calls(db):
    class Boom:
        def holdings(self):
            raise AssertionError("계획이 없으면 KIS를 부르지 않는다")

    assert sync(db, Boom(), date(2026, 12, 9)) == []


class _Resp:
    def __init__(self, body, tr_cont=""):
        self._body, self.headers = body, {"tr_cont": tr_cont}

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def test_client_reads_fills_across_pages_with_cached_token(tmp_path):
    token = tmp_path / "token.json"
    token.write_text(json.dumps({"access_token": "tok", "expires_at": (datetime.now() + timedelta(hours=3)).isoformat()}))
    row = {"ord_dt": "20261208", "sll_buy_dvsn_cd": "02", "pdno": "klac", "ft_ccld_qty": "3", "ft_ccld_unpr3": "151.0000"}
    replies = [
        _Resp({"rt_cd": "0", "output": [row], "ctx_area_fk200": "FK", "ctx_area_nk200": "NK"}, "M"),
        _Resp({"rt_cd": "0", "output": [{**row, "sll_buy_dvsn_cd": "01", "ord_dt": "20261220"}, {**row, "ft_ccld_qty": "0"}]}),
    ]
    calls = []

    class Http:
        @staticmethod
        def get(url, headers, params, timeout):
            calls.append((headers["authorization"], headers["tr_id"], headers["tr_cont"], dict(params)))
            return replies.pop(0)

        @staticmethod
        def post(*a, **k):
            raise AssertionError("토큰이 살아 있으면 새로 발급하지 않는다")

    got = KisClient("k", "s", "1234567801", token, http=Http).fills(date(2026, 12, 3), date(2026, 12, 21))
    assert [(f["date"], f["side"], f["ticker"], f["qty"], f["price"]) for f in got] == [
        (date(2026, 12, 8), "buy", "KLAC", D("3"), D("151.0000")),
        (date(2026, 12, 20), "sell", "KLAC", D("3"), D("151.0000")),
    ]
    assert calls[0][:3] == ("Bearer tok", "TTTS3035R", "") and calls[0][3]["CANO"] == "12345678"
    assert calls[1][2] == "N" and calls[1][3]["CTX_AREA_FK200"] == "FK"

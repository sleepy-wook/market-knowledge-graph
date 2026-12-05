"""선택 부품: KIS 잔고 · 체결로 샀다 · 팔았다 자동 기록. 가짜 KIS만 쓴다(실제 호출 없음)."""

import json
import os
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from onto import plans
from onto.kis import KisClient, sync

KLAC = 319201
D = Decimal


class FakeKis:
    def __init__(self, held=None, fills=()):
        self.held = {t: {"qty": D(str(q)), "avg": D(str(a))} for t, (q, a) in (held or {}).items()}
        self._fills = list(fills)

    def holdings(self):
        return self.held

    def fills(self, start, end):
        return [f for f in self._fills if start <= f["date"] <= end]


def fill(day, side, qty, price, month=12):
    on = date(2026, month, day)
    return {"date": on, "side": side, "ticker": "KLAC", "qty": D(str(qty)), "price": D(str(price)), "ref": f"{on}-{side}{qty}"}


@pytest.fixture
def plan(db):
    db.execute("INSERT INTO company VALUES (%s, 'KLAC', 'KLA CORP')", (KLAC,))
    plans.set_plan(db, KLAC, entry=150, stop=135, target=180, on=date(2026, 12, 3))
    return db


def only(conn, status="all"):
    (p,) = plans.list_plans(conn, status, private=True)
    return p


def trades(p):
    return [(e["happened"].day, e["kind"], e["price"], e["weight"]) for e in p["events"] if e["kind"] in ("buy", "sell")]


def test_each_fill_is_its_own_line_with_weight(plan):
    kis = FakeKis({"KLAC": (4, 151.5)}, [fill(8, "buy", 1, "150.0000"), fill(9, "buy", 3, 152)])
    assert sync(plan, kis, date(2026, 12, 10)) == ["KLAC 샀음 150 (2026-12-08)", "KLAC 샀음 152 (2026-12-09)"]
    p = only(plan)
    assert trades(p) == [(8, "buy", D("150"), 25), (9, "buy", D("152"), 75)]
    assert (p["status"], p["bought"], p["shares"], p["remaining_pct"]) == ("holding", D("151.5"), D("4"), 100)
    assert p["events"][-1]["note"] == "KIS 자동 기록"
    assert sync(plan, kis, date(2026, 12, 11)) == []  # 다시 돌려도 늘지 않음(주문번호로 가림)


def test_position_bought_before_plan_keeps_real_dates(plan):
    """계획(12-03)보다 먼저 나눠 산 물량: 예전에 사고 다 판 것(10월)은 빼고 지금 물량의 체결만 들어간다."""
    old = [fill(5, "buy", 10, 120, month=10), fill(20, "sell", 10, 130, month=10)]
    kis = FakeKis({"KLAC": (100, 171.975)}, old + [fill(16, "buy", 50, 187.87, month=11), fill(25, "buy", 50, 156.08, month=11)])
    sync(plan, kis, date(2026, 12, 4))
    p = only(plan)
    assert [(e["happened"], e["price"], e["weight"]) for e in p["events"] if e["kind"] == "buy"] == [
        (date(2026, 11, 16), D("187.87"), 50),
        (date(2026, 11, 25), D("156.08"), 50),
    ]
    assert p["bought"] == D("171.98")


def test_start_not_found_uses_balance_average(plan):
    assert sync(plan, FakeKis({"KLAC": (7, 140.2512)}), date(2026, 12, 4)) == ["KLAC 샀음 140.25 (2026-12-04, 잔고 평균 매입가)"]
    p = only(plan)
    assert "잔고 평균 매입가" in p["events"][-1]["note"] and p["shares"] == D("7")
    later = FakeKis({"KLAC": (10, 143)}, [fill(4, "buy", 99, 1), fill(7, "buy", 3, 150)])  # 12-04까지는 이미 반영된 것
    assert sync(plan, later, date(2026, 12, 8)) == ["KLAC 샀음 150 (2026-12-07)"]


def test_partial_sell_keeps_holding_full_exit_closes(plan):
    buys = [fill(8, "buy", 4, 151)]
    sync(plan, FakeKis({"KLAC": (4, 151)}, buys), date(2026, 12, 9))
    half = buys + [fill(15, "sell", 2, 170)]
    assert sync(plan, FakeKis({"KLAC": (2, 151)}, half), date(2026, 12, 16)) == ["KLAC 팔았음 170 (2026-12-15)"]
    p = only(plan)
    assert (p["status"], p["remaining_pct"], p["shares"], p["return_pct"]) == ("holding", 50, D("2"), None)
    out = half + [fill(20, "sell", 2, 186)]
    assert sync(plan, FakeKis({}, out), date(2026, 12, 21)) == ["KLAC 팔았음 186 (2026-12-20)", "KLAC 다 팔아 끝남"]
    p = only(plan)
    assert (p["status"], p["closed"], p["sold"], p["return_pct"]) == ("closed", date(2026, 12, 20), D("178"), "17.9")
    assert trades(p)[1:] == [(15, "sell", D("170"), 50), (20, "sell", D("186"), 50)]


def test_bought_and_sold_between_runs(plan):
    kis = FakeKis({}, [fill(8, "buy", 2, 151), fill(9, "sell", 2, 140)])
    assert sync(plan, kis, date(2026, 12, 10))[-1] == "KLAC 다 팔아 끝남"
    assert only(plan)["exit"] == "manual" and only(plan)["return_pct"] == "-7.3"


def test_spoken_buy_without_qty_closes_only_when_gone(plan):
    plans.record_trade(plan, KLAC, "buy", 151, on=date(2026, 12, 8))  # 말로 적음: 수량 모름
    part = [fill(15, "sell", 2, 170)]
    assert sync(plan, FakeKis({"KLAC": (2, 151)}, part), date(2026, 12, 16)) == []  # 아직 잔고에 있음
    assert sync(plan, FakeKis({}, part + [fill(20, "sell", 2, 186)]), date(2026, 12, 21)) == ["KLAC 팔았음 178 (2026-12-20)"]
    assert only(plan)["status"] == "closed"


def test_gone_without_sell_fill_is_reported_not_guessed(plan):
    plans.record_trade(plan, KLAC, "buy", 151, qty=3, on=date(2026, 12, 8))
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
    row = {"ord_dt": "20261208", "odno": "0030", "sll_buy_dvsn_cd": "02", "pdno": "klac", "ft_ccld_qty": "3", "ft_ccld_unpr3": "151.0000"}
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
    assert [(f["date"], f["side"], f["ticker"], f["qty"], f["price"], f["ref"]) for f in got] == [
        (date(2026, 12, 8), "buy", "KLAC", D("3"), D("151.0000"), "20261208-0030"),
        (date(2026, 12, 20), "sell", "KLAC", D("3"), D("151.0000"), "20261220-0030"),
    ]
    assert calls[0][:3] == ("Bearer tok", "TTTS3035R", "") and calls[0][3]["CANO"] == "12345678"
    assert calls[1][2] == "N" and calls[1][3]["CTX_AREA_FK200"] == "FK"


def test_settings_can_come_from_another_program(tmp_path, monkeypatch):
    """허브는 onto의 .env를 dict로 읽어 넘긴다: 그 dict만으로 열리고, 프로세스 환경은 건드리지 않는다."""
    from onto.kis import holdings_source

    monkeypatch.delenv("KIS_APP_KEY", raising=False)
    keys = tmp_path / "keys.env"
    keys.write_text('KIS_APP_KEY=a\nKIS_APP_SECRET="b"\nKIS_ACCOUNT_NO=c\nOTHER=x\n', encoding="utf-8")
    conf = {"ONTO_KIS_ENV": str(keys), "ONTO_KIS_TOKEN_FILE": str(tmp_path / "token.json")}
    c = KisClient.from_env(conf)
    assert (c.key, c.secret, c.account, c.token_file.name) == ("a", "b", "c", "token.json")
    assert "KIS_APP_KEY" not in os.environ and "KIS_APP_KEY" not in conf
    assert holdings_source({}) is None and callable(holdings_source(conf))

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
    return {
        "date": on,
        "side": side,
        "ticker": "KLAC",
        "qty": D(str(qty)),
        "price": D(str(price)),
        "ref": f"{on}-{side}{qty}",
    }


@pytest.fixture
def plan(db):
    db.execute("INSERT INTO company VALUES (%s, 'KLAC', 'KLA CORP')", (KLAC,))
    plans.set_plan(db, KLAC, entry=150, stop=135, target=180, on=date(2026, 12, 3))
    return db


def only(conn, status="all"):
    (p,) = plans.list_plans(conn, status, private=True)
    return p


def trades(p):
    return [
        (e["happened"].day, e["kind"], e["price"], e["weight"]) for e in p["events"] if e["kind"] in ("buy", "sell")
    ]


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
    kis = FakeKis(
        {"KLAC": (100, 171.975)}, old + [fill(16, "buy", 50, 187.87, month=11), fill(25, "buy", 50, 156.08, month=11)]
    )
    sync(plan, kis, date(2026, 12, 4))
    p = only(plan)
    assert [(e["happened"], e["price"], e["weight"]) for e in p["events"] if e["kind"] == "buy"] == [
        (date(2026, 11, 16), D("187.87"), 50),
        (date(2026, 11, 25), D("156.08"), 50),
    ]
    assert p["bought"] == D("171.98")


def test_start_not_found_uses_balance_average(plan):
    assert sync(plan, FakeKis({"KLAC": (7, 140.2512)}), date(2026, 12, 4)) == [
        "KLAC 샀음 140.25 (2026-12-04, 잔고 평균 매입가)"
    ]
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
    assert sync(plan, FakeKis({}, part + [fill(20, "sell", 2, 186)]), date(2026, 12, 21)) == [
        "KLAC 팔았음 178 (2026-12-20)"
    ]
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
    token.write_text(
        json.dumps({"access_token": "tok", "expires_at": (datetime.now() + timedelta(hours=3)).isoformat()})
    )
    row = {
        "ord_dt": "20261208",
        "odno": "0030",
        "sll_buy_dvsn_cd": "02",
        "pdno": "klac",
        "ft_ccld_qty": "3",
        "ft_ccld_unpr3": "151.0000",
    }
    replies = [
        _Resp({"rt_cd": "0", "output": [row], "ctx_area_fk200": "FK", "ctx_area_nk200": "NK"}, "M"),
        _Resp(
            {
                "rt_cd": "0",
                "output": [{**row, "sll_buy_dvsn_cd": "01", "ord_dt": "20261220"}, {**row, "ft_ccld_qty": "0"}],
            }
        ),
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


# 내 종목 한 장: sync-kis가 %만 계산해 portfolio_day에 하루 한 줄, /api/plans의 "mine"으로 나간다
START = date(2026, 6, 1)


def series(steps, n=101, start=100.0):
    """수익률 steps(i)로 쌓은 일별 종가 n개, 오래된 것부터."""
    out, p = [], start
    for i in range(n):
        if i:
            p *= 1 + steps(i)
        out.append((START + timedelta(days=i), D(str(round(p, 6)))))
    return out


def wiggle(i):
    return 0.01 * ((i * 7) % 5 - 2)


class FakeKisDaily(FakeKis):
    def __init__(self, held, closes, cash=0):
        super().__init__()
        self.held = {
            t: {"qty": D(str(q)), "avg": D(str(a)), "now": D(str(n)), "ex": "NASD"} for t, (q, a, n) in held.items()
        }
        self._closes, self._cash = closes, cash

    def closes(self, ticker, ex):
        return self._closes.get(ticker, [])

    def cash(self):
        if isinstance(self._cash, Exception):
            raise self._cash
        return self._cash


def test_m1_weights_concentration_and_percentages():
    from onto.kis import portfolio

    held = {t: {"qty": D(q), "avg": D(a), "now": D(n)} for t, (q, a, n) in
            {"AAA": ("10", "80", "100"), "BBB": ("3", "250", "200"), "CCC": ("24", "100", "100"),
             "DDD": ("5", "10", "0"), "EEE": ("1", "10", "0")}.items()}  # fmt: skip
    closes = {"CCC": [(START, D("98")), (START + timedelta(days=1), D("100"))], "DDD": [(START, D("0.01"))]}
    got = portfolio(held, closes, {"CCC": D("90")})
    rows = got["holdings"]
    assert [r["ticker"] for r in rows] == ["CCC", "AAA", "BBB", "DDD"]  # 큰 순서. EEE는 가격이 없어 뺀다
    assert abs(sum(r["weight"] for r in rows) - 100) <= 0.1 and rows[0]["weight"] == 60.0
    assert got["unpriced"] == ["EEE"] and rows[-1]["weight"] == 0.0  # DDD: 현재가 0이면 마지막 종가(0.01)
    assert (got["top1"], got["top3"], got["n_eff"]) == (60.0, 100.0, 2.2)  # 1 ÷ (0.6² + 0.25² + 0.15²) = 2.247
    ccc, aaa = rows[0], rows[1]
    assert (ccc["day_pct"], ccc["to_stop_pct"], aaa["vs_avg_pct"], aaa["to_stop_pct"], aaa["day_pct"]) == (
        "2.0", "-10.0", "25.0", None, None,
    )  # fmt: skip
    assert set(ccc) == {"ticker", "weight", "day_pct", "vs_avg_pct", "to_stop_pct"}  # 수량 · 금액 · 가격 없음
    assert got["cash_pct"] is None  # 현금을 모르면 주식끼리 100%
    # 달러 현금(주식 평가액과 같은 금액)을 넣으면 주식 + 현금이 100%, 실질 종목 수는 주식끼리라 그대로
    got = portfolio(held, closes, {"CCC": D("90")}, cash=D("4000.05"))
    assert got["cash_pct"] == 50.0 and abs(sum(r["weight"] for r in got["holdings"]) + got["cash_pct"] - 100) <= 0.1
    assert (got["holdings"][0]["weight"], got["top1"], got["top3"], got["n_eff"]) == (30.0, 30.0, 50.0, 2.2)


def test_m2_moving_together_needs_enough_shared_days():
    from onto.kis import portfolio

    held = {t: {"qty": D(1), "avg": D(1), "now": D(100)} for t in ("AAA", "BBB", "CCC", "NEW")}
    closes = {
        "AAA": series(wiggle),
        "BBB": series(wiggle),
        "CCC": series(lambda i: -wiggle(i)),
        "NEW": series(wiggle, n=50),
    }  # fmt: skip  NEW: 상장한 지 얼마 안 돼 함께 잰 날이 49일
    got = portfolio(held, closes, {})
    assert got["pairs"] == [{"a": "AAA", "b": "BBB", "corr": 1.0, "days": 100}]
    assert got["loose"] == 2  # AAA · CCC와 BBB · CCC는 -1.0, NEW가 낀 짝은 세지도 않는다
    from onto.kis import _corr, _returns

    assert round(_corr(_returns(closes["AAA"]), _returns(closes["CCC"]))[0], 2) == -1.0
    one = portfolio({"AAA": held["AAA"]}, closes, {})
    assert (one["pairs"], one["loose"], one["top1"], one["n_eff"]) == ([], 0, 100.0, 1.0)


def test_m3_one_row_per_day_and_stops_come_from_plans(plan):
    from onto.kis import snapshot

    kis = FakeKisDaily({"KLAC": (4, 151, 150), "AAA": (1, 50, 50)}, {"KLAC": series(wiggle)})
    plans.record_trade(plan, KLAC, "buy", 151, qty=4, on=date(2026, 12, 8))
    snapshot(plan, kis, date(2026, 12, 9))
    kis.held["AAA"]["qty"], kis._cash = D(12), RuntimeError("KIS 응답 오류")  # 현금을 못 읽어도 주식 비중은 나온다
    body = snapshot(plan, kis, date(2026, 12, 9))
    assert body["cash_pct"] is None
    rows = plan.execute("SELECT day, body FROM portfolio_day").fetchall()
    assert len(rows) == 1 and rows[0]["body"] == body  # 같은 날 다시 돌리면 덮어쓴다
    assert [(h["ticker"], h["weight"], h["to_stop_pct"]) for h in body["holdings"]] == [
        ("AAA", 50.0, None), ("KLAC", 50.0, "-10.0"),  # 비중이 같으면 티커 순
    ]  # fmt: skip


def test_m4_m6_public_api_has_percentages_only(plan):
    from starlette.testclient import TestClient

    from onto.kis import snapshot
    from onto.mcp_server import web_app

    web = TestClient(web_app(os.environ["ONTO_TEST_DSN"]))
    plan.commit()
    assert web.get("/api/plans").json()["mine"] == {
        "day": None, "reason": "잔고를 아직 읽지 않았습니다.", "holdings": [], "pairs": [], "moved": [],
    }  # fmt: skip
    plans.record_trade(plan, KLAC, "buy", 151, qty=40, on=date(2026, 12, 8))
    kis = FakeKisDaily({"KLAC": (40, 151, 163.37), "AAA": (7, 10, 20)}, {"KLAC": series(wiggle)}, cash=D("12345.67"))
    snapshot(plan, kis, date.today())
    plan.commit()
    got = web.get("/api/plans").json()

    def keys(v):
        if isinstance(v, dict):
            return set(v) | set().union(*map(keys, v.values()))
        if isinstance(v, list):
            return set().union(*map(keys, v)) if v else set()
        return set()

    assert not keys(got) & {"qty", "shares", "avg", "now", "price_now", "value", "amount", "total"}
    assert got["mine"]["day"] == str(date.today()) and got["mine"]["holdings"][0]["name"] == "KLA CORP"
    assert "163.37" not in web.get("/api/plans").text and "40" not in str(got["mine"])
    assert got["mine"]["cash_pct"] == 64.91 and "12345" not in web.get("/api/plans").text  # 현금도 %로만


def test_client_reads_usd_cash(tmp_path):
    token = tmp_path / "token.json"
    token.write_text(
        json.dumps({"access_token": "tok", "expires_at": (datetime.now() + timedelta(hours=3)).isoformat()})
    )
    calls = []
    body = {"rt_cd": "0", "output2": [{"crcy_cd": "JPY", "frcr_dncl_amt_2": "9"},
                                      {"crcy_cd": "USD", "frcr_dncl_amt_2": "53523.720000"}]}  # fmt: skip

    class Http:
        @staticmethod
        def get(url, headers, params, timeout):
            calls.append((url, headers["tr_id"], params["NATN_CD"], params["CANO"]))
            return _Resp(body)

    kis = KisClient("k", "s", "1234567801", token, http=Http)
    assert kis.cash() == D("53523.72")
    assert calls == [(
        "https://openapi.koreainvestment.com:9443/uapi/overseas-stock/v1/trading/inquire-present-balance",
        "CTRP6504R", "840", "12345678",
    )]  # fmt: skip
    body["output2"] = []
    assert kis.cash() == D(0)  # 달러 줄이 없으면 0


def test_m5_moved_indicator_with_my_companys_10k_quote(plan):
    from onto import graph
    from onto.kis import snapshot
    from onto.queries import mine

    today = date(2026, 12, 3)
    plan.execute("INSERT INTO series VALUES ('brent', '브렌트유', '$', 'EIA', 'https://eia.gov'), "
                 "('y2', '2년물 금리', '%', 'FRED', 'https://fred.stlouisfed.org'), "
                 "('dollar', '달러 지수', '지수', 'FRB', 'https://fred.stlouisfed.org')")  # fmt: skip
    for i in range(500):
        d = today - timedelta(days=499 - i)
        jump = 20 if i >= 470 else 0  # 브렌트 · 달러는 마지막 30일에 크게 뛴다
        plan.execute("INSERT INTO observation VALUES ('brent', %s, %s, %s), ('y2', %s, %s, %s), ('dollar', %s, %s, %s)",
                     (d, 80 + 0.001 * i + jump, d, d, 4 + 0.001 * i, d, d, 100 + 0.001 * i + jump, d))  # fmt: skip
    plan.execute("INSERT INTO filing VALUES ('0000319201-26-000027', '10-K', '2026-08-06', '{}', 'klac-20260630.htm')")
    plan.execute("INSERT INTO filing_company VALUES ('0000319201-26-000027', %s)", (KLAC,))
    for s, q, verdict in (
        ("brent", "Higher oil prices could raise our expenses.", True),
        ("y2", "Interest rates affect us.", True),
        ("dollar", "Translation adjustments are included in AOCI.", False),
    ):  # fmt: skip  달러 인용은 달러에 영향받는다는 문장이 아니라고 판정됨
        plan.execute(
            "INSERT INTO exposure VALUES (%s, %s, 2, %s, '0000319201-26-000027', 'test', %s)", (KLAC, s, q, verdict)
        )
    plans.record_trade(plan, KLAC, "buy", 151, qty=4, on=date(2026, 12, 2))
    snapshot(plan, FakeKisDaily({"KLAC": (4, 151, 150)}, {}), today)
    got = mine(plan, today)
    (m,) = got["moved"]  # 달러는 크게 움직였지만 인용이 아니오로 판정돼 빠진다
    assert (m["ticker"], m["indicator"], m["quote"], m["said"]) == (
        "KLAC", "브렌트유", "Higher oil prices could raise our expenses.", date(2026, 8, 6),
    )  # fmt: skip
    assert m["move"] >= 0.5 and m["url"].endswith("/000031920126000027/klac-20260630.htm")
    brent = next(n for n in graph.read(plan, today)["nodes"] if n["id"] == "series:brent")
    assert m["times"] == round(abs(brent["change"]) / brent["usual"], 1) and m["times"] > 3  # 평소의 몇 배
    assert not [x for x in graph.read(plan, today)["links"] if x["from"] == "series:dollar"]  # 지도에서도 빠진다
    assert (
        plan.execute("SELECT count(*) AS n FROM exposure WHERE series_id = 'dollar'").fetchone()["n"] == 1
    )  # DB엔 남음
    assert mine(plan, today - timedelta(days=1))["day"] is None  # 그 전날에는 저장한 줄이 없다
    assert (
        got["stale"],
        mine(plan, today + timedelta(days=3))["stale"],
        mine(plan, today + timedelta(days=4))["stale"],
    ) == (
        False,
        False,
        True,
    )  # fmt: skip  3일 넘게 지나야 오래됨(일 · 월요일의 토요일 줄은 정상)


def test_m7_recent_filings_last_week_and_next_fomc(plan):
    from onto.kis import snapshot
    from onto.queries import mine

    day = date(2026, 12, 10)
    for acc, filed, items in (
        ("a-1", "2026-12-08", "{2.02,9.01}"),
        ("a-2", "2026-12-07", "{5.02,7.01,9.01}"),
        ("a-3", "2026-12-05", "{5.07}"),
        ("a-4", "2026-12-04", "{9.01}"),
        ("a-5", "2026-11-01", "{2.02}"),
    ):  # fmt: skip  5.07 · 9.01만, 30일 밖은 빠진다
        plan.execute("INSERT INTO filing VALUES (%s, '8-K', %s, %s, 'x.htm')", (acc, filed, items))
        plan.execute("INSERT INTO filing_company VALUES (%s, %s)", (acc, KLAC))
    plan.execute(
        "INSERT INTO upcoming VALUES ('fomc', '2026-12-09', 'FOMC 결정', 'u'), ('fomc', '2026-12-16', 'FOMC 결정', 'u')"
    )
    kis = FakeKisDaily({"KLAC": (4, 151, 150), "AAA": (6, 50, 50)}, {"KLAC": series(wiggle)}, cash=D(300))
    snapshot(plan, kis, day - timedelta(days=8))  # KLAC 50, AAA 25, 현금 25
    kis.held = {"KLAC": kis.held["KLAC"], "BBB": {"qty": D(2), "avg": D(30), "now": D(30), "ex": "NASD"}}
    kis._cash = D(540)
    snapshot(plan, kis, day)  # KLAC 50, BBB 5, 현금 45
    got = mine(plan, day)
    assert [(f["ticker"], f["filed"], f["what"]) for f in got["filings"]] == [
        ("KLAC", date(2026, 12, 8), "실적 발표"), ("KLAC", date(2026, 12, 7), "임원 교체"),
    ]  # fmt: skip
    assert got["filings"][0]["url"].startswith("https://www.sec.gov/Archives/") and got["filings"][0]["url"].endswith(
        "x.htm"
    )
    assert got["last_close"] == str(series(wiggle)[-1][0])
    assert got["week"] == {
        "day": day - timedelta(days=8),
        "changes": [],
        "cash_pp": 20.0,
        "new": ["BBB"],
        "gone": ["AAA"],
    }
    assert got["next_fomc"] == {"day": date(2026, 12, 16), "in_days": 6, "url": "u"}
    plan.execute("DELETE FROM portfolio_day WHERE day < %s", (day,))
    assert mine(plan, day)["week"] is None  # 14일 안에 비교할 줄이 없으면 숨긴다

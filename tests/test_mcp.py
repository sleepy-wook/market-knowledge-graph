"""과제 5: MCP 읽기 도구 4개가 DB의 사실을 출처 url과 함께 돌려준다(M5). Postgres(ONTO_TEST_DSN)가 필요하다."""

import asyncio
import os
from datetime import date

import pytest
from conftest import make_llm
from fastmcp import Client

from onto.ingest import add_company, watch_add, watch_remove
from onto.mcp_server import build_server

TOOLS = {"find_company", "recent_filings", "insider_trades", "company_relations", "watchlist", "whats_new"}
PLAN_TOOLS = {"set_plan", "record_trade", "my_plans"}  # test_plans.py
FLOW_TOOLS = {"flow_asof", "add_event", "add_claim"}  # test_flow.py
CHECK_TOOLS = {"check_holdings"}


@pytest.fixture
def server(db, fake_fetch):
    add_company(db, "KLAC", fake_fetch, make_llm("customers_good"), date(2026, 11, 1))
    return build_server(os.environ["ONTO_TEST_DSN"])


def call(server, tool: str, **args):
    async def go():
        async with Client(server) as c:
            return (await c.call_tool(tool, args)).structured_content

    return asyncio.run(go())


def test_tool_names(server):
    async def names():
        async with Client(server) as c:
            return {t.name for t in await c.list_tools()}

    assert asyncio.run(names()) == TOOLS | PLAN_TOOLS | FLOW_TOOLS | CHECK_TOOLS


def test_find_company_by_old_name(server):
    out = call(server, "find_company", query="KLA-Tencor")
    assert out["company"] == {"cik": 319201, "ticker": "KLAC", "name": "KLA CORP"}
    assert call(server, "find_company", query="없는회사")["company"] is None


def test_recent_filings_with_urls(server):
    out = call(server, "recent_filings", company="klac", since="2026-07-01")
    assert out["company"]["ticker"] == "KLAC"
    assert [f["filed"] for f in out["filings"]] == ["2026-11-06", "2026-10-28", "2026-08-06", "2026-07-28"]
    assert out["filings"][1]["items"] == ["2.02", "9.01"]
    assert all(f["url"].startswith("https://www.sec.gov/Archives/") for f in out["filings"])


def test_insider_trades_exact_numbers(server):
    out = call(server, "insider_trades", company="KLAC", since="2026-11-01")
    sale = out["trades"][0]
    assert (sale["owner_name"], sale["code"], sale["shares"], sale["price"], sale["plan_10b5_1"]) == (
        "WALLACE RICHARD P",
        "S",
        "72014",
        "149.02",
        True,
    )
    assert sale["traded"] == "2026-11-10" and sale["url"].endswith("/000119312526458307/ownership.xml")
    assert len(out["trades"]) == 9


def test_relations_with_quote_and_source(server):
    out = call(server, "company_relations", company="KLA Corp")
    tsmc = [r for r in out["relations"] if r["object_cik"] == 1046179]
    assert {r["fiscal_year"] for r in tsmc} == {2024, 2025, 2026}
    assert all(r["source_url"].endswith("klac-20260630.htm") and r["quote"] for r in tsmc)
    assert any(r["object_name"] is None and r["share"] == "approximately 19%" for r in out["relations"])


def test_unknown_company_says_not_in_graph(server):
    out = call(server, "recent_filings", company="NVDA")
    assert out["company"] is None and out["filings"] == [] and "onto add" in out["note"]


def test_whats_new_is_only_the_watched_since_that_day(server, db, fake_fetch):
    assert call(server, "watchlist")["watch"] == [] and call(server, "whats_new", since="2026-11-01")["filings"] == []
    watch_add(db, "KLAC", fake_fetch, date(2026, 11, 20))
    db.commit()
    assert [(w["ticker"], w["added"]) for w in call(server, "watchlist")["watch"]] == [("KLAC", "2026-11-20")]
    out = call(server, "whats_new", since="2026-11-01")
    assert all(f["ticker"] == "KLAC" and f["filed"] >= "2026-11-01" and f["form"] != "4" for f in out["filings"])
    assert ("2026-11-06", "8-K") in {(f["filed"], f["form"]) for f in out["filings"]}
    assert len(out["trades"]) == 9 and out["trades"][0]["url"].endswith("/000119312526458307/ownership.xml")
    watch_remove(db, "KLAC")
    db.commit()
    assert call(server, "whats_new", since="2026-11-01") == {"filings": [], "trades": []}


def _keys(v) -> set:
    if isinstance(v, dict):
        return set(v) | {k for x in v.values() for k in _keys(x)}
    return {k for x in v for k in _keys(x)} if isinstance(v, list) else set()


@pytest.fixture
def holding(db, fake_fetch):
    """KLAC: 10-01에 계획(손절 750 · 익절 1000), 잔고 평균 800 · 현재가 880. 기준금리 3.75 → 4.00(10-29 발표)."""
    from onto import plans

    db.execute(  # 지표는 원래 flow-sync가 넣는다. 영향 선은 있는 지표로만 생긴다
        "INSERT INTO series (id, name, unit, source, url) VALUES "
        "('policy', '기준금리 상단', '%', '연준', 'https://fred.stlouisfed.org/series/DFEDTARU'), "
        "('cpi', '소비자물가', '전년 대비 %', 'BLS', 'https://fred.stlouisfed.org/series/CPIAUCSL'), "
        "('dollar', '달러 지수', '지수', '연준', 'https://fred.stlouisfed.org/series/DTWEXBGS')"
    )
    add_company(db, "KLAC", fake_fetch, make_llm("customers_good"), date(2026, 11, 1))
    db.execute("UPDATE exposure SET verdict = (series_id <> 'dollar')")  # 달러 인용은 판정이 아니오
    plans.set_plan(db, 319201, entry=820, stop=750, target=1000, reason="AI 장비 수요가 이어진다", on=date(2026, 10, 1))
    db.execute(
        "INSERT INTO observation (series_id, period, value, known) VALUES "
        "('policy', '2026-09-17', 3.75, '2026-09-17'), ('policy', '2026-10-29', 4.00, '2026-10-29'), "
        # 물가는 지수로 쌓이고 화면에는 전년 대비 %로 보인다: 8월 +4.0%(09-11 발표), 10월 +5.0%(11-10 발표)
        "('cpi', '2025-08-01', 290, '2025-09-11'), ('cpi', '2025-10-01', 300, '2025-11-13'), "
        "('cpi', '2026-08-01', 301.6, '2026-09-11'), ('cpi', '2026-10-01', 315, '2026-11-10')"
    )
    db.commit()
    return db


def test_check_holdings_lays_facts_since_the_plan_beside_the_price(holding):
    from decimal import Decimal

    held = {
        "KLAC": {"qty": Decimal(3), "avg": Decimal(800), "now": Decimal(880)},
        "ZZZZ": {"qty": 1, "avg": 10, "now": 11},
    }
    got = call(build_server(os.environ["ONTO_TEST_DSN"], holdings=lambda: held), "check_holdings")
    klac, zzzz = got["items"]
    assert (klac["ticker"], klac["since"], klac["held"], klac["plan"]["reason"]) == (
        "KLAC",
        "2026-10-01",
        True,
        "AI 장비 수요가 이어진다",
    )
    assert klac["price"] == {
        "now": "880",
        "avg": "800",
        "vs_avg_pct": "10.0",
        "to_stop_pct": "-14.8",
        "to_target_pct": "13.6",
    }
    assert klac["last_earnings"] == "2026-10-28" and klac["filings"][0]["filed"] >= "2026-10-01"
    assert all(f["filed"] >= "2026-10-01" and f["url"].startswith("https://www.sec.gov/") for f in klac["filings"])
    rates = next(e for e in klac["exposures"] if e["indicator"] == "기준금리 상단")
    assert (rates["then"], rates["now"], rates["change"]) == (
        "3.75",
        "4.00",
        "0.25",
    ) and "rising interest rates" in rates["quote"]
    assert rates["url"].endswith("klac-20260630.htm")
    prices = next(e for e in klac["exposures"] if e["indicator"] == "소비자물가")  # 지수가 아니라 화면에 보이는 % 끼리
    assert (prices["then"], prices["now"], prices["change"]) == ("4.0", "5.0", "1.00")
    assert "달러 지수" not in {e["indicator"] for e in klac["exposures"]}  # 판정이 아니오인 인용은 지도처럼 숨긴다
    # 그래프에 없는 잔고 종목은 알린다. 수량은 나가지 않는다
    assert zzzz["in_graph"] is False and "ZZZZ" in got["note"]
    assert not _keys(got) & {"qty", "shares", "amount", "account"}


def test_check_holdings_works_without_the_broker(holding):
    def broken():
        raise RuntimeError("KIS down")

    for server in (
        build_server(os.environ["ONTO_TEST_DSN"]),
        build_server(os.environ["ONTO_TEST_DSN"], holdings=lambda: None),
        build_server(os.environ["ONTO_TEST_DSN"], holdings=broken),
    ):
        got = call(server, "check_holdings")
        [klac] = got["items"]
        assert klac["held"] is False and klac["price"] == {} and klac["plan"]["stop"] == "750"
    assert "잔고를 못 읽음" in got["note"]

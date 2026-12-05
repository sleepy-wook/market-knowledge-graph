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

    assert asyncio.run(names()) == TOOLS | PLAN_TOOLS | FLOW_TOOLS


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

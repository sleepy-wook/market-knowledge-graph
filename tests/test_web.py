"""마일스톤 3: 공개 화면 세 장과 그래프 자료(G1~G5). Postgres(ONTO_TEST_DSN)가 필요하다.
/api/plans에 수량이 안 나가는 것은 test_plans(P5)가 본다."""

import os
from datetime import date

import pytest
from conftest import make_llm
from starlette.testclient import TestClient

from onto import plans
from onto.ingest import add_company
from onto.mcp_server import build_server, web_app

KLAC, TSM = "c319201", "c1046179"


@pytest.fixture
def web(db, fake_fetch):
    add_company(db, "KLAC", fake_fetch, make_llm("customers_good"), date(2026, 11, 1))
    plans.set_plan(db, 319201, entry=150, stop=135, target=180, reason="장부는 그래프에 안 나간다", on=date(2026, 12, 3))
    plans.record_trade(db, 319201, "buy", 151, qty=40, on=date(2026, 12, 8))
    db.commit()
    return TestClient(web_app(os.environ["ONTO_TEST_DSN"]))


def test_g1_links_point_at_listed_nodes(web):
    g = web.get("/api/graph").json()
    ids = {n["id"] for n in g["nodes"]}
    assert len(ids) == len(g["nodes"]) and {KLAC, TSM} <= ids
    assert g["links"] and all(link["source"] in ids and link["target"] in ids for link in g["links"])
    klac = next(n for n in g["nodes"] if n["id"] == KLAC)
    assert (klac["kind"], klac["label"], klac["last_filed"]) == ("company", "KLAC", "2026-11-12") and klac["filings"] > 0


def test_g2_customer_link_carries_sec_source(web):
    g = web.get("/api/graph").json()
    (link,) = [x for x in g["links"] if (x["source"], x["target"]) == (KLAC, TSM)]
    assert link["kind"] == "customer" and [y["fiscal_year"] for y in link["years"]] == [2026, 2025, 2024]
    assert link["years"][0]["url"].startswith("https://www.sec.gov/Archives/edgar/data/319201/")
    assert "more than 10% of total revenues" in link["years"][0]["quote"]
    unnamed = [n for n in g["nodes"] if n.get("unnamed")]  # 이름을 안 밝힌 고객은 가장 최근 해 것만 점이 된다
    assert unnamed and all(n["label"].startswith("이름 미공개 고객") for n in unnamed)


def test_g3_one_persons_trades_are_one_link(web):
    g = web.get("/api/graph").json()
    insider = [x for x in g["links"] if x["kind"] == "insider"]
    assert sum(x["count"] for x in insider) == 9 and len({x["source"] for x in insider}) == len(insider)
    wallace = next(n for n in g["nodes"] if n["label"] == "WALLACE RICHARD P")
    (link,) = [x for x in insider if x["source"] == wallace["id"]]
    assert wallace["kind"] == "person" and link["target"] == KLAC and link["last"] == link["trades"][0]["traded"]
    assert len(link["trades"]) == min(link["count"], 5) and link["trades"][0]["url"].endswith(".xml")
    assert (link["trades"][0]["code"], link["trades"][0]["price"]) == ("S", "149.02")


def test_g4_graph_has_nothing_from_the_ledger(web):
    r = web.get("/api/graph")

    def keys(v):
        if isinstance(v, dict):
            return set(v) | {k for x in v.values() for k in keys(x)}
        return {k for x in v for k in keys(x)} if isinstance(v, list) else set()

    assert not keys(r.json()) & {"qty", "entry", "stop", "reason", "bought", "sold", "remaining_pct", "events", "weight"}
    assert "장부는 그래프에" not in r.text


def test_g5_three_pages_and_no_tool_endpoint(web):
    for path in ("/", "/plans", "/market"):
        r = web.get(path)
        assert r.status_code == 200 and "text/html" in r.headers["content-type"] and 'href="/site.css"' in r.text
    assert "text/css" in web.get("/site.css").headers["content-type"]
    assert web.post("/mcp").status_code == 404 and web.post("/api/graph").status_code == 405  # 화면만: 도구 길 없음, 읽기만
    assert web.get("/api/plans").json()["plans"][0]["ticker"] == "KLAC"
    full = TestClient(build_server(os.environ["ONTO_TEST_DSN"]).http_app())  # 혼자 켤 때는 도구와 화면이 함께
    assert full.get("/api/graph").status_code == 200
    tools_only = TestClient(build_server(os.environ["ONTO_TEST_DSN"], web=False).http_app())  # 허브에 끼울 때는 화면 길이 없다
    assert tools_only.get("/api/graph").status_code == 404 and tools_only.get("/").status_code == 404

"""마일스톤 2: 매매 계획 장부(P1~P5). Postgres(ONTO_TEST_DSN)가 필요하다."""

import asyncio
import os
from datetime import date

import pytest
from fastmcp import Client
from starlette.testclient import TestClient

from onto.mcp_server import build_server

D = date(2026, 12, 3)


@pytest.fixture
def server(db, fake_fetch):
    db.commit()
    return build_server(os.environ["ONTO_TEST_DSN"], fetch=fake_fetch)


def call(server, tool: str, **args):
    async def go():
        async with Client(server) as c:
            return (await c.call_tool(tool, args)).structured_content

    return asyncio.run(go())


def klac(server, **kw):
    return call(server, "set_plan", company="KLAC", **kw)


def only(server, status="open"):
    (plan,) = call(server, "my_plans", status=status)["plans"]
    return plan


def test_p1_set_then_read(server):
    out = klac(server, entry=150, stop=135, target=180, reason="실적 뒤 눌림", on="2026-12-03")
    assert out["ok"] and out["company"]["cik"] == 319201  # 그래프에 없던 회사는 SEC 목록으로 회사 줄만 생김
    p = only(server)
    assert (p["ticker"], p["entry"], p["stop"], p["target"], p["status"]) == ("KLAC", "150", "135", "180", "waiting")
    assert p["reason"] == "실적 뒤 눌림" and p["created"] == "2026-12-03"
    assert [e["kind"] for e in p["events"]] == ["set"]


def test_p2_change_keeps_old_value(server):
    klac(server, entry=150, stop=135, target=180, on="2026-12-03")
    assert klac(server, stop=140, reason="추세 확인", on="2026-12-05")["result"] == "change"
    p = only(server)
    assert (p["entry"], p["stop"], p["target"]) == ("150", "140", "180")
    assert p["events"][1] == {
        "happened": "2026-12-05",
        "kind": "change",
        "changes": {"stop": ["135", "140"]},
        "price": None,
        "note": "추세 확인",
    }
    assert klac(server, stop=140)["result"] == "same" and len(only(server)["events"]) == 2  # 같은 값이면 기록 안 늘음


def test_p3_buy_sell_closes_with_return(server):
    klac(server, entry=150, stop=135, target=180, on="2026-12-03")
    assert call(server, "record_trade", company="KLAC", side="buy", price=151, on="2026-12-08")["status"] == "holding"
    assert klac(server, stop=155, on="2026-12-15")["ok"]  # 보유 중에는 손절을 진입가 위로 올릴 수 있다
    assert call(server, "record_trade", company="KLAC", side="sell", price=178, on="2026-12-20")["status"] == "closed"
    assert call(server, "my_plans")["plans"] == []
    p = only(server, "closed")
    assert (p["status"], p["closed"], p["bought"], p["sold"], p["return_pct"], p["exit"]) == (
        "closed",
        "2026-12-20",
        "151",
        "178",
        "17.9",
        "manual",
    )
    assert klac(server, entry=160, stop=150, target=200)["result"] == "set"  # 끝난 뒤엔 같은 종목에 새 계획


@pytest.mark.parametrize(
    "prices",
    [
        {"entry": 150, "stop": 155, "target": 180},  # 손절이 진입보다 높음
        {"entry": 150, "stop": 135, "target": 140},  # 익절이 진입보다 낮음
        {"entry": 150, "stop": 135},  # 새 계획인데 익절가 없음
        {"entry": -1, "stop": 135, "target": 180},
    ],
)
def test_p4_bad_prices_rejected(server, prices):
    out = klac(server, **prices)
    assert out["ok"] is False and out["error"]
    assert call(server, "my_plans", status="all")["plans"] == []


def test_p4_order_of_trades(server):
    klac(server, entry=150, stop=135, target=180)
    assert call(server, "record_trade", company="KLAC", side="sell", price=178)["ok"] is False  # 사기 전에 팔 수 없음
    call(server, "record_trade", company="KLAC", side="buy", price=151)
    assert call(server, "record_trade", company="KLAC", side="buy", price=152)["ok"] is False  # 나눠 사기 없음
    assert klac(server, entry=149)["ok"] is False  # 산 뒤에는 진입가를 못 고침
    assert call(server, "set_plan", company="ZZZZ", entry=1, stop=0.5, target=2)["ok"] is False  # 없는 티커


def test_p5_public_page_has_no_amounts(server):
    klac(server, entry=150, stop=135, target=180, reason="<b>굵게</b>", on="2026-12-03")
    call(server, "record_trade", company="KLAC", side="buy", price=151, on="2026-12-08")
    web = TestClient(server.http_app())
    home = web.get("/")
    assert home.status_code == 200 and "text/html" in home.headers["content-type"]
    (p,) = web.get("/api/plans").json()["plans"]
    assert set(p) == {
        "ticker", "name", "entry", "stop", "target", "reason", "status", "created", "closed",
        "bought", "sold", "return_pct", "exit", "events",
    }  # fmt: skip
    assert set(p["events"][0]) == {"happened", "kind", "changes", "price", "note"}
    assert web.post("/api/plans").status_code == 405  # 공개 주소로는 읽기만

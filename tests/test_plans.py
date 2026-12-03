"""마일스톤 2: 매매 계획 장부(P1~P5). Postgres(ONTO_TEST_DSN)가 필요하다."""

import asyncio
import os
from datetime import date

import pytest
from fastmcp import Client
from starlette.testclient import TestClient

from onto.mcp_server import build_server, web_app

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
        "weight": None,
        "qty": None,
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
    assert klac(server, entry=149)["ok"] is False  # 산 뒤에는 진입가를 못 고침
    assert call(server, "set_plan", company="ZZZZ", entry=1, stop=0.5, target=2)["ok"] is False  # 없는 티커


def trade(server, side, price, qty, on):
    return call(server, "record_trade", company="KLAC", side=side, price=price, qty=qty, on=on)


def test_p7_split_buys_and_sells(server):
    """나눠 사고 나눠 팔기: 체결마다 한 줄, 평균가 · 비중, 다 팔아야 끝남."""
    klac(server, entry=150, stop=135, target=180, on="2026-12-03")
    trade(server, "buy", 150, 30, "2026-12-08")
    assert trade(server, "buy", 160, 10, "2026-12-10")["status"] == "holding"  # 추가 매수
    assert trade(server, "sell", 170, 20, "2026-12-15")["status"] == "holding"  # 일부만 팔면 보유 그대로
    p = only(server)
    assert (p["bought"], p["sold"], p["shares"], p["remaining_pct"], p["return_pct"]) == ("152.5", "170", "20", 50, None)
    assert [(e["price"], e["qty"], e["weight"]) for e in p["events"][1:]] == [
        ("150", "30", 75), ("160", "10", 25), ("170", "20", 50),
    ]  # fmt: skip
    assert trade(server, "sell", 180, 21, "2026-12-20")["ok"] is False  # 가진 것보다 많이 팔 수 없음
    assert trade(server, "sell", 180, 20, "2026-12-20")["status"] == "closed"
    p = only(server, "closed")
    assert (p["sold"], p["return_pct"], p["shares"]) == ("175", "14.8", None)


def test_p5_public_page_has_no_amounts(server):
    klac(server, entry=150, stop=135, target=180, reason="<b>굵게</b>", on="2026-12-03")
    trade(server, "buy", 151, 40, "2026-12-08")
    web = TestClient(server.http_app())
    home = web.get("/")
    assert home.status_code == 200 and "text/html" in home.headers["content-type"]
    (p,) = web.get("/api/plans").json()["plans"]
    assert set(p) == {
        "ticker", "name", "entry", "stop", "target", "reason", "status", "created", "closed",
        "bought", "sold", "remaining_pct", "return_pct", "exit", "events",
    }  # fmt: skip  수량(shares)은 없다
    assert set(p["events"][1]) == {"happened", "kind", "changes", "price", "note", "weight"}  # 수량(qty) 대신 비중
    assert p["events"][1]["weight"] == 100 and "40" not in web.get("/api/plans").text
    assert web.post("/api/plans").status_code == 405  # 공개 주소로는 읽기만
    tools_only = TestClient(build_server(os.environ["ONTO_TEST_DSN"], web=False).http_app())
    assert tools_only.get("/api/plans").status_code == 404  # 다른 서버에 끼울 때는 화면 길이 없다
    page_only = TestClient(web_app(os.environ["ONTO_TEST_DSN"]))  # --web-only: 화면만, 도구 길(/mcp)은 없다
    assert page_only.get("/api/plans").json()["plans"][0]["ticker"] == "KLAC" and page_only.get("/").status_code == 200
    assert page_only.post("/mcp").status_code == 404

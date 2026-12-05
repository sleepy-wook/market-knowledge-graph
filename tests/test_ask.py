"""마일스톤 10: AI가 매일 묻고 답한 것. AI는 정해 둔 답을 차례로 내는 가짜다. Postgres(ONTO_TEST_DSN)가 필요하다."""

import json
import os
from datetime import date

import pytest
from conftest import make_llm
from starlette.testclient import TestClient

from onto import ask
from onto.ingest import add_company
from onto.mcp_server import web_app

TODAY = date(2026, 11, 20)
USAGE = {"in": 100, "out": 10}


def text(s: str) -> dict:
    return {"content": [{"type": "text", "text": s}], "usage": USAGE}


def use(name: str, **args) -> dict:
    return {"content": [{"type": "text", "text": "찾아본다"}, {"type": "tool_use", "id": "t1", "name": name, "input": args}], "usage": USAGE}  # fmt: skip


def script(*turns):
    """turns를 차례로 내는 가짜 chat. 함수면 그때까지의 messages를 받아 답을 만든다(도구가 돌려준 링크를 베끼는 데 쓴다)."""
    left = list(turns)

    def chat(system, messages, tools):
        chat.calls.append((system, messages, tools))
        t = left.pop(0)
        return t(messages) if callable(t) else t

    chat.calls, chat.model = [], "fake-model"
    return chat


def cite_first_url(messages) -> dict:
    got = json.loads(messages[-1]["content"][0]["content"])
    return text("정리하면 이렇다.\n" + json.dumps({"answer": "KLA는 11월 6일에 8-K를 냈다고 SEC 목록에 있다.", "sources": [got[0]["url"]]}, ensure_ascii=False))  # fmt: skip


QUESTION = text('{"question": "KLA는 최근 무엇을 공시했나?"}')


@pytest.fixture
def loaded(db, fake_fetch):
    add_company(db, "KLAC", fake_fetch, make_llm("customers_good"), date(2026, 11, 1))
    return db


def test_subjects_are_picked_by_numbers():
    node = lambda id, type, **k: {"id": id, "type": type, "label": id, "score": 0.5, "parts": {"move": 0.0}, **k}
    g = {
        "nodes": [
            node("story:1", "story", size=1.2), node("story:2", "story", size=3.4),
            node("series:a", "indicator", parts={"move": 0.9}), node("series:b", "indicator", parts={"move": 0.2}),
            node("company:1", "company", date="2026-11-01"), node("company:2", "company", date="2026-11-19"),
            node("event:x", "event"),
        ]
    }  # fmt: skip
    assert [(s["type"], s["id"]) for s in ask.subjects(g)] == [("story", "story:2"), ("indicator", "series:a"), ("company", "company:2")]  # fmt: skip
    assert ask.subjects({"nodes": [node("event:x", "event")]}) == []


def test_an_answer_is_stored_with_its_steps_and_sources(loaded):
    chat = script(QUESTION, use("recent_filings", ticker="KLAC", days=60), cite_first_url)
    out = ask.sync(loaded, chat, TODAY)
    assert (out["subjects"], out["stored"], out["rejected"], out["tokens"]) == (1, 1, 0, {"in": 300, "out": 30})
    [row] = ask.read(loaded)["items"]
    assert (row["n"], row["subject"]["type"], row["question"], row["model"]) == (1, "company", "KLA는 최근 무엇을 공시했나?", "fake-model")  # fmt: skip
    said, called = row["steps"]
    assert said == {"text": "찾아본다"} and (called["tool"], called["input"]) == (
        "recent_filings",
        {"ticker": "KLAC", "days": 60},
    )
    assert called["output"][0]["filed"] == "2026-11-06" and row["sources"] == [called["output"][0]["url"]]
    assert row["answer"].startswith("KLA는") and "sec.gov" in row["sources"][0]
    assert chat.calls[0][2] == [] and [t["name"] for t in chat.calls[1][2]] == ["find", "node", "recent_filings"]


@pytest.mark.parametrize(
    "final",
    [
        '{"answer": "그렇다.", "sources": ["https://example.com/made-up"]}',  # 도구가 돌려주지 않은 링크
        '{"answer": "그렇다.", "sources": []}',  # 출처 없음
        '{"answer": "자세한 것은 https://example.com/x 에 있다.", "sources": ["URL"]}',  # 답 속에 지어낸 링크
        "답을 JSON으로 내지 않았다",
    ],
)
def test_an_answer_whose_links_no_tool_returned_is_dropped(loaded, final):
    def last(messages):
        url = json.loads(messages[-1]["content"][0]["content"])[0]["url"]
        return text(final.replace("URL", url))

    out = ask.sync(loaded, script(QUESTION, use("recent_filings", ticker="KLAC", days=60), last), TODAY)
    assert (out["stored"], out["rejected"]) == (0, 1) and ask.read(loaded)["items"] == []


def test_a_second_run_on_the_same_day_asks_nothing(loaded):
    ask.sync(loaded, script(QUESTION, use("recent_filings", ticker="KLAC", days=60), cite_first_url), TODAY)
    again = ask.sync(loaded, script(), TODAY)  # 한 번이라도 부르면 빈 목록에서 꺼내다 실패한다
    assert (again["stored"], again["skipped"], again["tokens"]) == (0, 1, {"in": 0, "out": 0})


def test_tools_only_read_the_public_graph(loaded):
    assert [t["name"] for t in ask.TOOLS] == ["find", "node", "recent_filings"]
    g = ask._plain(ask.graph.read(loaded, TODAY, TODAY))
    tools = ask.make_tools(loaded, g, TODAY)
    [hit] = tools["find"]({"text": "없는낱말 klac", "type": "company"})  # 낱말 하나만 맞아도 찾는다
    assert tools["find"]({"text": "없는낱말"}) == []
    got = tools["node"]({"id": hit["id"]})
    assert (
        got["node"]["label"] == "KLAC" and got["links"] and all(x["url"].startswith("https://") for x in got["links"])
    )
    assert "error" in tools["node"]({"id": "company:0"})
    assert not {"qty", "shares", "account", "price"} & set(json.dumps([got, hit]).replace('"', " ").split())


def test_public_page_and_api_show_the_latest_day(loaded):
    web = TestClient(web_app(os.environ["ONTO_TEST_DSN"]))
    assert web.get("/api/ask").json() == {"day": None, "items": []}
    ask.sync(loaded, script(QUESTION, use("recent_filings", ticker="KLAC", days=60), cite_first_url), TODAY)
    page = web.get("/ask")
    assert page.status_code == 200 and 'href="/site.css"' in page.text and 'aria-current="page">질문' in page.text
    body = web.get("/api/ask").json()
    assert body["day"] == "2026-11-20" and [q["question"] for q in body["items"]] == ["KLA는 최근 무엇을 공시했나?"]
    assert web.get("/api/ask?day=2026-11-19").json()["items"] == [] and web.get("/api/ask?day=x").status_code == 400
    assert not {"qty", "shares", "account"} & set(web.get("/api/ask").text.replace('"', " ").split())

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


BUY = "KLAC 지금 사도 돼요?"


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
    # 회사가 맨 앞(첫 질문 "사도 돼요?"). 이름이 나온 이야기가 없으면 공시가 가장 최근인 회사
    assert [(s["type"], s["id"]) for s in ask.subjects(g)] == [("company", "company:2"), ("story", "story:2"), ("indicator", "series:a")]  # fmt: skip
    # 이름이 나온 이야기가 있으면 그 이야기가 큰 회사(공시가 더 옛날이어도)
    g["links"] = [
        {"from": "story:1", "to": "company:2", "kind": "story"},
        {"from": "story:2", "to": "company:1", "kind": "story"},
    ]
    assert ask.subjects(g)[0]["id"] == "company:1"
    assert ask.subjects({"nodes": [node("event:x", "event")]}) == []


def test_an_answer_is_stored_with_its_steps_and_sources(loaded):
    chat = script(use("recent_filings", ticker="KLAC", days=60), cite_first_url)
    out = ask.sync(loaded, chat, TODAY)
    assert (out["subjects"], out["stored"], out["rejected"], out["tokens"]) == (1, 1, 0, {"in": 200, "out": 20})
    [row] = ask.read(loaded)["items"]
    # 회사 질문은 AI에게 묻지 않는다: 개미가 실제로 하는 말 그대로
    assert (row["n"], row["subject"]["type"], row["question"], row["model"]) == (1, "company", BUY, "fake-model")
    said, called = row["steps"]
    assert said == {"text": "찾아본다"} and (called["tool"], called["input"]) == (
        "recent_filings",
        {"ticker": "KLAC", "days": 60},
    )
    assert called["output"][0]["filed"] == "2026-11-06" and row["sources"] == [called["output"][0]["url"]]
    assert row["answer"].startswith("KLA는") and "sec.gov" in row["sources"][0]
    assert chat.calls[0][0] == ask.SYSTEM_BUY and chat.calls[0][1][0]["content"] == BUY
    assert [t["name"] for t in chat.calls[0][2]] == ["find", "node", "recent_filings"]


def test_story_and_indicator_questions_are_asked_like_a_retail_investor():
    assert "개미" in ask.ASK and "해요체" in ask.ASK and "Do not ask what to buy or sell" in ask.ASK
    assert "Never answer that" in ask.SYSTEM_BUY and "자료가 없어요" in ask.SYSTEM_BUY


@pytest.mark.parametrize(
    "final",
    [
        '{"answer": "그렇다.", "sources": ["https://example.com/made-up"]}',  # 도구가 돌려주지 않은 링크
        '{"answer": "그렇다.", "sources": []}',  # 출처 없음
        '{"answer": "자세한 것은 https://example.com/x 에 있다.", "sources": ["URL"]}',  # 답 속에 지어낸 링크
        "답을 JSON으로 내지 않았다",
        '{"answer": "공시가 좋아서 지금 사세요.", "sources": ["URL"]}',  # 사라
        '{"answer": "실적 발표 뒤에 오를 거예요.", "sources": ["URL"]}',  # 전망
        '{"answer": "목표가는 공시에 없어요. 매수 추천은 못 해요.", "sources": ["URL"]}',
    ],
)
def test_an_answer_whose_links_no_tool_returned_is_dropped(loaded, final):
    def last(messages):
        url = json.loads(messages[-1]["content"][0]["content"])[0]["url"]
        return text(final.replace("URL", url))

    out = ask.sync(loaded, script(use("recent_filings", ticker="KLAC", days=60), last), TODAY)
    assert (out["stored"], out["rejected"]) == (0, 1) and ask.read(loaded)["items"] == []


# 출처를 옮긴 사실은 지나가야 한다(버리면 그날 사기 질문이 통째로 빠진다)
FACTS = [
    "살지 말지는 말하지 않을게요. 대신 사기 전에 볼 것을 모았어요.\n1. 최근에 있었던 일: 회사 두 곳과 계약했다고 공시했어요.",
    "KLAC 지금 사도 돼요?라는 질문에는 답하지 않아요.",
    "공시에 따르면 회사는 금리가 오를 것으로 예상되면 고객 투자가 줄 수 있다고 밝혔어요.",
    "위원회는 적절할 때 금리를 내릴 것이라고 했어요.",
    "공시에 나온 장기 목표가 2026년 매출 140억 달러예요.",
    "큰 고객은 TSMC예요. 다른 고객사도 괜찮은 비중이라고 적혀 있어요.",
    "회사는 중국 고객에게 장비를 팔아야 하는데 수출 규제가 있다고 밝혔어요.",
    "공시에 따르면 회사는 자사주를 사는 게 좋다고 이사회가 판단해 매입 한도를 늘렸어요.",
    "이야기 제목: '저평가된 반도체 장비주 KLAC'라는 기사가 있었어요.",
]
# 읽는 사람에게 사라 · 팔아라 · 들고 있어라라고 하거나 스스로 내다본 말은 버린다
ADVICES = [
    "네, 지금 사도 돼요.", "지금 사도 될 것 같아요.", "사지 마세요.", "팔지 마세요, 계속 들고 계세요.", "손절하세요.",
    "지금이 살 때예요.", "매수 타이밍으로 보여요.", "분할 매수를 고려해 보세요.", "주가가 올라갈 거예요.",
    "주가가 오를 가능성이 커요.", "전망이 밝아요.", "더 떨어지기 전에 정리하는 게 나아요.", "좋은 종목이라 담아 볼 만해요.",
    "I'd buy it now.",
]  # fmt: skip


@pytest.mark.parametrize("line", FACTS)
def test_a_sourced_fact_is_not_taken_for_advice(line):
    assert not ask.ADVICE.search(line)


@pytest.mark.parametrize("line", ADVICES)
def test_advice_to_the_reader_is_caught(line):
    assert ask.ADVICE.search(line)


def test_a_second_run_on_the_same_day_asks_nothing(loaded):
    ask.sync(loaded, script(use("recent_filings", ticker="KLAC", days=60), cite_first_url), TODAY)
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


def test_public_api_shows_the_latest_day(loaded):
    web = TestClient(web_app(os.environ["ONTO_TEST_DSN"]))
    assert web.get("/api/ask").json() == {"day": None, "items": []}
    ask.sync(loaded, script(use("recent_filings", ticker="KLAC", days=60), cite_first_url), TODAY)
    assert web.get("/ask").status_code == 404  # 질문 쪽은 첫 화면에 합쳤다
    body = web.get("/api/ask").json()
    assert body["day"] == "2026-11-20" and [q["question"] for q in body["items"]] == [BUY]
    assert web.get("/api/ask?day=2026-11-19").json()["items"] == [] and web.get("/api/ask?day=x").status_code == 400
    assert not {"qty", "shares", "account"} & set(web.get("/api/ask").text.replace('"', " ").split())


def test_other_questions_are_written_by_the_ai_in_its_own_words(loaded, monkeypatch):
    s = {"id": "series:brent", "type": "indicator", "label": "브렌트유", "why": "", "links": []}
    monkeypatch.setattr(ask, "subjects", lambda g: [s])
    chat = script(
        text('{"question": "유가 오르면 어떤 회사가 영향받아요?"}'),
        use("recent_filings", ticker="KLAC"),
        cite_first_url,
    )
    assert ask.sync(loaded, chat, TODAY)["stored"] == 1
    assert chat.calls[0][1][0]["content"].startswith(ask.ASK) and chat.calls[1][0] == ask.SYSTEM
    assert ask.read(loaded)["items"][0]["question"] == "유가 오르면 어떤 회사가 영향받아요?"
    # 사라 · 팔아라를 묻는 질문은 쓰지 않는다
    monkeypatch.setattr(ask, "subjects", lambda g: [s | {"id": "series:y10"}])
    out = ask.sync(loaded, script(text('{"question": "금리 오르는데 지금 사도 돼요?"}')), date(2026, 11, 21))
    assert (out["stored"], out["rejected"]) == (0, 1)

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


Q = "기준금리 상단이 움직이면 영향받는다고 밝힌 회사는 어디예요?"


@pytest.fixture
def loaded(db, fake_fetch, monkeypatch):
    """KLAC(공시 · 10-K)와, 소재 하나(질문 Q)로 고정한 그날의 질문."""
    add_company(db, "KLAC", fake_fetch, make_llm("customers_good"), date(2026, 11, 1))
    s = {"id": "series:policy", "type": "exposure", "label": "기준금리 상단", "why": "", "question": Q}
    monkeypatch.setattr(ask, "subjects", lambda g: [s])
    return db


def test_questions_are_filled_in_by_code_from_the_numbers():
    week = lambda move, change, pct=None: {"move": move, "change": change, "pct": pct}
    ind = lambda id, label, w: {"id": id, "type": "indicator", "label": label, "week": w}
    g = {
        "nodes": [
            ind("series:btc", "비트코인", week(1.0, -16277.15, -27.4)), ind("series:y10", "10년물 국채 금리", week(0.52, 0.15)),
            ind("series:dollar", "달러 지수", week(0.0, 0.0, 0.0)), ind("series:cpi", "소비자물가", None),
            {"id": "fed", "type": "fed", "label": "연준"}, {"id": "company:1", "type": "company", "label": "KLAC"},
        ],
        "links": [{"from": "series:dollar", "to": "company:1", "kind": "exposure"}] * 2
        + [{"from": "series:cpi", "to": "company:1", "kind": "exposure"}],
        "upcoming": [{"kind": "fomc", "day": "2026-12-09", "title": "FOMC 결정", "url": "https://x"}],
    }  # fmt: skip
    asked = lambda g: [(s["type"], s["question"]) for s in ask.subjects(g)]
    assert asked(g) == [
        ("move", "비트코인이 일주일 새 27.4% 떨어졌던데 왜 그렇대요?"),
        ("fed", "12월 9일 FOMC 결정 앞두고, 지난번 연준 성명엔 뭐라고 나왔어요?"),
        ("exposure", "달러 지수가 움직이면 영향받는다고 밝힌 회사는 어디예요?"),  # 둘 다 안 움직였으면 연결이 많은 쪽
    ]
    # 단위가 %인 지표는 %p, 받침 없으면 '가', 오르면 '올랐던데'. 7일 안 FOMC가 없으면 지난 성명이 걱정한 것
    g["nodes"][0]["week"] = week(0.1, -800.0, -1.5)
    g["upcoming"] = []
    assert asked(g)[:2] == [
        ("move", "10년물 국채 금리가 일주일 새 0.15%p 올랐던데 왜 그렇대요?"),
        ("fed", "지난번 연준 성명에선 무엇을 걱정한다고 했어요?"),
    ]
    assert all("사도 돼" not in q for _, q in asked(g))  # 사도 되냐는 질문은 더 없다
    # 움직임이 모두 0이면 ①, 연준 점이 없으면 ②, 10-K 연결이 없으면 ③을 건너뛴다
    flat = {"nodes": [ind("series:dollar", "달러 지수", week(0.0, 0.0, 0.0)), ind("series:cpi", "소비자물가", None)], "links": []}
    assert ask.subjects(flat) == []


def test_an_answer_is_stored_with_its_steps_and_sources(loaded):
    chat = script(use("recent_filings", ticker="KLAC", days=60), cite_first_url)
    out = ask.sync(loaded, chat, TODAY)
    assert (out["subjects"], out["stored"], out["rejected"], out["tokens"]) == (1, 1, 0, {"in": 200, "out": 20})
    [row] = ask.read(loaded)["items"]
    # 질문은 코드가 채운 문장 그대로(AI에게 묻지 않는다)
    assert (row["n"], row["subject"]["type"], row["question"], row["model"]) == (1, "exposure", Q, "fake-model")
    said, called = row["steps"]
    assert said == {"text": "찾아본다"} and (called["tool"], called["input"]) == (
        "recent_filings",
        {"ticker": "KLAC", "days": 60},
    )
    assert called["output"][0]["filed"] == "2026-11-06" and row["sources"] == [called["output"][0]["url"]]
    assert row["answer"].startswith("KLA는") and "sec.gov" in row["sources"][0]
    first = chat.calls[0][1][0]["content"]  # 질문 그대로 + 그 질문을 만든 점(출발점) id
    assert chat.calls[0][0] == ask.SYSTEM and first.startswith(Q) and "node id series:policy" in first
    assert [t["name"] for t in chat.calls[0][2]] == ["find", "node", "recent_filings"]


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


# 출처를 옮긴 사실은 지나가야 한다(버리면 그날 질문이 통째로 빠진다)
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
    assert body["day"] == "2026-11-20" and [q["question"] for q in body["items"]] == [Q]
    assert web.get("/api/ask?day=2026-11-19").json()["items"] == [] and web.get("/api/ask?day=x").status_code == 400
    assert not {"qty", "shares", "account"} & set(web.get("/api/ask").text.replace('"', " ").split())

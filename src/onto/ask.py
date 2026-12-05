"""AI가 매일 묻고 답한 것: 공개 화면에 "온톨로지를 AI가 실제로 쓰는 모습"을 보여 준다(방문자가 누를 때는 AI를 부르지 않는다).

  소재    코드가 숫자로 고른다: 크기가 가장 큰 이야기 · 가장 많이 움직인 지표 · 공시가 가장 최근인 회사(SUBJECTS)
  질문    AI가 그 소재로 한 문장을 쓴다
  답      AI가 읽기 도구 3개(TOOLS)를 직접 부르며 답한다. 부른 도구 · 넣은 값 · 돌려받은 것을 차례로 적어 둔다
  검사    출처 링크와 답 속 링크가 도구가 돌려준 링크인지 코드가 대조한다. 아니거나 출처가 없으면 버린다
  저장    ask 표(날 · 번호). 같은 날 다시 돌리면 이미 있는 번호는 건너뛴다(AI 0번)

도구는 공개 그래프(graph.read)와 공시 목록만 읽는다. 수량이 나오는 것 · 쓰는 것은 없다.
"사라 · 팔아라와 전망을 쓰지 말라"는 지시(SYSTEM)일 뿐이고 코드로 거르지는 않는다.

chat(system, messages, tools) -> {"content": [블록], "usage": {"in", "out"}}
  블록: {"type": "text", "text"} | {"type": "tool_use", "id", "name", "input"}  (테스트는 가짜를 넘긴다)
"""

import json
import re
from datetime import date, timedelta

from psycopg.types.json import Jsonb

from onto import graph, queries

MAX_TURNS = 6  # 한 질문에서 AI가 도구를 부를 수 있는 차례 수
MAX_ROWS = 12  # 도구 한 번이 돌려주는 줄 수(AI가 읽는 양과 화면에 실리는 양을 함께 줄인다)
FORMS = ("8-K", "10-Q", "10-K")

SYSTEM = """You answer one question for visitors of a public site, using only the tools given.
The tools read a knowledge graph of US companies, macro indicators, Fed statements, world events and news stories.
Every link in the graph is a sentence some source actually stated, with its URL.

Rules:
- Use the tools to look things up. State only what the tool results say. If they do not answer the question, say so.
- Say "the source says ..." rather than asserting causes yourself. Do not connect facts that no source connected.
- No investment advice, no buy/sell wording, no forecasts or price targets.
- Write the answer in Korean, plain words, 3 to 6 sentences.
- Finish with one JSON object and nothing after it:
  {"answer": "...", "sources": ["url", ...]}
  "sources" lists 1 to 5 URLs, each copied exactly from a tool result. Do not put URLs inside "answer"."""

ASK = """Write one question in Korean that a curious visitor might ask about the subject below.
The question must be answerable from a knowledge graph that holds sourced facts and quotes (not opinions or forecasts).
The graph cannot rank, measure "how unusual" or explain on its own: it can only show what sources stated.
So ask what sources said about the subject or what it is connected to ("links" below lists its connections),
not how big a move was. Do not ask what to buy or sell, and do not ask about the future. One sentence, under 60 characters.
Reply with one JSON object: {"question": "..."}

Subject: """

TOOLS = [
    {
        "name": "find",
        "description": "Search the graph's nodes by words (Korean labels; tickers; company names; English headlines of "
        "stories). A node matching any word is returned, best match first. Optional type: indicator | fed | event | story | company | listed | customer | filing. Returns id, type, label, date.",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "type": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "node",
        "description": "One node by id (from find) with its details (an indicator's 'change' is its value minus the value "
        "91 days earlier; a story's 'lines' are its headlines by day) and its links: the other end, kind "
        "(fed statement, law = a goal the Federal Reserve Act gives the Fed, article, customer, exposure from a 10-K, "
        "filing, story), the day stated, the quoted sentence, "
        "the source and its url.",
        "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
    },
    {
        "name": "recent_filings",
        "description": "SEC filings (8-K, 10-Q, 10-K) of a company in the graph over the last N days, newest first, with urls. "
        "8-K items: 2.02 results, 5.02 officer change, 1.01 material agreement, 8.01 other.",
        "input_schema": {
            "type": "object",
            "properties": {"ticker": {"type": "string"}, "days": {"type": "integer"}},
            "required": ["ticker"],
        },
    },
]


def subjects(g: dict) -> list[dict]:
    """그날 그래프에서 소재를 숫자로 고른다(없는 종류는 건너뛴다). 행: {"id", "type", "label", "why", "links"}
    links: 그 점에 이어진 선의 종류와 반대쪽 이름(질문을 쓸 때 무엇을 물을 수 있는지 알려 준다)."""
    label = {n["id"]: n["label"] for n in g["nodes"]}
    by = {}
    for n in g["nodes"]:
        by.setdefault(n["type"], []).append(n)
    picks = [
        ("story", lambda n: (n["size"], n["id"]), "평소 대비 가장 크게 튄 이야기"),
        ("indicator", lambda n: (n["parts"]["move"], n["id"]), "평소 움직임에 비해 가장 많이 움직인 지표"),
        ("company", lambda n: (str(n.get("date") or ""), n["score"], n["id"]), "공시가 가장 최근에 들어온 회사"),
    ]
    out = []
    for kind, key, why in picks:
        if by.get(kind):
            n = max(by[kind], key=key)
            ends = [
                (x["kind"], x["to"] if x["from"] == n["id"] else x["from"])
                for x in g.get("links", [])
                if n["id"] in (x["from"], x["to"])
            ]
            links = [f"{k}: {label.get(o, o)}" for k, o in ends[:8]]
            out.append({"id": n["id"], "type": kind, "label": n["label"], "why": why, "links": links})
    return out


def _slim(n: dict) -> dict:
    """화면용 긴 배열을 줄인 점: 값 그래프는 끝 6점만, 이야기 줄은 끝 MAX_ROWS줄만."""
    n = {k: v for k, v in n.items() if k not in ("parts", "score")}
    if "spark" in n:
        n["spark"] = n["spark"][-6:]
    if "lines" in n:
        n["lines"] = n["lines"][-MAX_ROWS:]
    return n


def make_tools(conn, g: dict, today: date) -> dict:
    """도구 이름 -> 함수(입력 dict) -> 돌려줄 값. 모두 읽기만 한다."""
    nodes = {n["id"]: n for n in g["nodes"]}

    def words_of(n: dict) -> str:
        """찾을 때 보는 글: 이름표 · 회사 이름 · id · 이야기의 티커와 날짜별 제목(우리말 한 줄과 영어 원제목)."""
        lines = [x.get("title", "") + " " + x.get("headline", "") for x in n.get("lines", [])]
        return " ".join([n["label"], n.get("name") or "", n["id"], *n.get("tickers", []), *lines]).lower()

    def find(a: dict) -> list[dict]:
        """낱말 가운데 하나라도 든 점을, 맞은 낱말이 많은 순 · 점수가 큰 순으로."""
        q, kind = str(a.get("text", "")).lower().split(), a.get("type")
        hits = []
        for n in g["nodes"]:
            got = sum(w in words_of(n) for w in q) if not kind or n["type"] == kind else 0
            if got:
                hits.append((got, n["score"], n))
        hits.sort(key=lambda h: (-h[0], -h[1]))
        return [{k: n.get(k) for k in ("id", "type", "label", "date")} for _, _, n in hits[:MAX_ROWS]]

    def node(a: dict) -> dict:
        n = nodes.get(str(a.get("id", "")))
        if n is None:
            return {"error": "그런 id의 점이 없다. find로 먼저 찾을 것"}
        links = [x for x in g["links"] if n["id"] in (x["from"], x["to"])]
        links.sort(key=lambda x: str(x["stated"]), reverse=True)  # 센 것 먼저, 같으면 최근 것 먼저
        links.sort(key=lambda x: -x["pull"])
        other = lambda x: x["to"] if x["from"] == n["id"] else x["from"]
        return {
            "node": _slim(n),
            "links": [
                {
                    "other": other(x),
                    "other_label": nodes[other(x)]["label"],
                    "direction": "out" if x["from"] == n["id"] else "in",
                    **{k: x.get(k) for k in ("kind", "stated", "quote", "source", "url")},
                }
                for x in links[:MAX_ROWS]
            ],
            "links_total": len(links),
        }

    def recent_filings(a: dict) -> list[dict]:
        days = max(1, min(int(a.get("days") or 30), 365))
        return queries.recent_filings(conn, str(a.get("ticker", "")), today - timedelta(days=days), FORMS)[:MAX_ROWS]

    return {"find": find, "node": node, "recent_filings": recent_filings}


def _plain(v):
    return json.loads(json.dumps(v, ensure_ascii=False, default=str))


def _urls(v, out: set) -> set:
    if isinstance(v, dict):
        for x in v.values():
            _urls(x, out)
    elif isinstance(v, list):
        for x in v:
            _urls(x, out)
    elif isinstance(v, str) and v.startswith("http"):
        out.add(v)
    return out


def _last_json(text: str) -> dict | None:
    """글 속 마지막 JSON 객체(풀이가 앞에 붙어도 읽는다). 없으면 None."""
    found, dec = None, json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text[m.start() :])
        except ValueError:
            continue
        if isinstance(obj, dict):
            found = obj
    return found


def answer(chat, tools: dict, question: str, used: dict) -> dict | None:
    """도구를 쓰는 답 한 번. {"steps", "answer", "sources"} 또는 검사에 걸리면 None.
    steps: [{"text": 중간에 쓴 글} | {"tool", "input", "output"}] 일어난 차례대로."""
    messages = [{"role": "user", "content": question}]
    steps, seen = [], set()
    for _ in range(MAX_TURNS + 1):
        r = chat(SYSTEM, messages, TOOLS)
        used["in"] += r["usage"]["in"]
        used["out"] += r["usage"]["out"]
        calls = [b for b in r["content"] if b["type"] == "tool_use"]
        text = "".join(b["text"] for b in r["content"] if b["type"] == "text").strip()
        if not calls:
            final = _last_json(text)
            if not final or not isinstance(final.get("answer"), str) or not isinstance(final.get("sources"), list):
                return None
            sources = [s for s in final["sources"] if isinstance(s, str)][:5]
            inside = set(re.findall(r"https?://[^\s)\]\"'>]+", final["answer"]))
            if not sources or not final["answer"].strip() or not (set(sources) | inside) <= seen:
                return None
            return {"steps": steps, "answer": final["answer"].strip(), "sources": sources}
        if text:
            steps.append({"text": text})
        results = []
        for c in calls:
            fn = tools.get(c["name"])
            try:
                out = _plain(fn(c["input"])) if fn else {"error": "없는 도구"}
            except (ValueError, TypeError, KeyError) as e:
                out = {"error": f"{type(e).__name__}: {e}"[:200]}
            _urls(out, seen)
            steps.append({"tool": c["name"], "input": c["input"], "output": out})
            results.append(
                {"type": "tool_result", "tool_use_id": c["id"], "content": json.dumps(out, ensure_ascii=False)}
            )
        messages += [{"role": "assistant", "content": r["content"]}, {"role": "user", "content": results}]
    return None  # 차례를 다 쓰고도 답을 내지 못함


def sync(conn, chat, today: date) -> dict:
    """오늘의 소재마다 질문과 답을 만들어 넣는다. {"subjects", "stored", "rejected", "skipped", "tokens": {"in", "out"}}"""
    g = _plain(graph.read(conn, today, today))
    tools = make_tools(conn, g, today)
    done = {r["n"] for r in conn.execute("SELECT n FROM ask WHERE day = %s", (today,))}
    used = {"in": 0, "out": 0}
    stats = {"subjects": 0, "stored": 0, "rejected": 0, "skipped": 0}
    for n, s in enumerate(subjects(g), 1):
        stats["subjects"] += 1
        if n in done:
            stats["skipped"] += 1
            continue
        r = chat(None, [{"role": "user", "content": ASK + json.dumps(s, ensure_ascii=False)}], [])
        used["in"] += r["usage"]["in"]
        used["out"] += r["usage"]["out"]
        q = (_last_json("".join(b["text"] for b in r["content"] if b["type"] == "text")) or {}).get("question")
        a = answer(chat, tools, q, used) if isinstance(q, str) and q.strip() else None
        if a is None:
            stats["rejected"] += 1
            continue
        conn.execute(
            "INSERT INTO ask (day, n, subject, question, steps, answer, sources, model) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            (today, n, Jsonb(s), q.strip(), Jsonb(a["steps"]), a["answer"], Jsonb(a["sources"]),
             getattr(chat, "model", "unknown")),
        )  # fmt: skip
        conn.commit()
        stats["stored"] += 1
    return {**stats, "tokens": used}


def read(conn, day: date | None = None) -> dict:
    """day(기본: 답이 있는 가장 최근 날)의 질문들. {"day", "items": [{"n", "subject", "question", "steps", "answer", "sources", "model"}]}"""
    if day is None:
        day = conn.execute("SELECT max(day) AS d FROM ask").fetchone()["d"]
    rows = conn.execute(
        "SELECT n, subject, question, steps, answer, sources, model FROM ask WHERE day = %s ORDER BY n", (day,)
    ).fetchall()
    return {"day": day, "items": rows}

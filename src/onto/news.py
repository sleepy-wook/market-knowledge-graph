"""바깥 사건: 위키백과 '오늘의 사건'(Portal:Current events) 날짜 목록에서 고른 줄을 사건으로 넣는다.

  받기    날짜마다 한 번(news_day에 적어 두 번 받지 않는다). 오늘 · 어제 페이지는 아직 채워지는 중이라 SETTLE일 지난 날까지만
  고르기  AI는 네 갈래에서만 고르고, 고른 줄을 글자 그대로 인용해야 한다. 그 줄에 기사 주소가 없으면 버린다. 한 주(월~일) WEEK_CAP건까지
  선      그 줄이 지표를 직접 말할 때만 "사건 → 지표"(인용이 그 줄 안에 있어야 한다). 출처는 위키백과 날짜 페이지
  저장    우리말 한 줄 제목, 그 줄 원문(quote), 원 기사 주소(url), 날짜 페이지(via). 기사 본문은 받지도 저장하지도 않는다

fetch(url) -> bytes, llm(prompt) -> str (테스트는 가짜를 넘긴다).
"""

import json
import re
from datetime import date, timedelta

from onto.extract import _json, verify_quote
from onto.flow import SERIES, _add_claim, _add_event

START = date(2026, 1, 1)
SETTLE = 2  # 이만큼(날) 지난 날까지만 받는다
WEEK_CAP = 3
API = "https://en.wikipedia.org/w/api.php?action=parse&page=Portal:Current_events/{page}&prop=wikitext&format=json"
PAGE = "https://en.wikipedia.org/wiki/Portal:Current_events/{page}"
# 위키백과는 이름표 없는 요청(requests 기본 이름표 포함)을 403으로 막고 "이름표를 달라"고 한다 → 하는 일을 적은 이름만(연락처 · 개인 정보 없음)
# 초당 1회로 받으면 일주일치쯤에서 429로 끊긴다(2026-12 확인) → cli는 6초에 한 번 받는다. 끊겨도 읽은 날은 남아 이어 받는다
USER_AGENT = "onto-news-sync/0.1 (reads Portal:Current_events once a day)"
SOURCE = "위키백과 오늘의 사건"
CATEGORIES = {
    "conflict": "war, armed attacks between states, sanctions",
    "policy": "economic decisions by central banks or governments (rates, budgets, shutdowns, debt)",
    "energy": "energy supply (oil and gas production, shipping routes, outages, OPEC decisions)",
    "trade": "trade and tariffs",
}

# 사건을 이을 수 있는 지표(flow.SERIES에 있는 것만)
INDICATORS = {
    "brent": "crude oil prices",
    "cpi_energy": "energy prices paid by US consumers",
    "cpi": "US consumer price inflation",
    "policy": "the Federal Reserve policy rate",
    "y2": "the 2-year US Treasury yield",
    "y10": "the 10-year US Treasury yield",
    "dollar": "the US dollar exchange rate",
    "unrate": "US unemployment",
}
assert set(INDICATORS) <= set(SERIES)

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_EXTERNAL = re.compile(r"\[(https?://[^\s\]]+)\s*([^\]]*)\]")
_TEMPLATE = re.compile(r"\{\{[^{}|]*\|([^{}]*)\}\}")
_WIKILINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")

PROMPT = """Below are news items for {day} from Wikipedia's "Current events" portal. Each line is "[context] item".
Pick the item that matters most for financial markets and the wider economy, if there is one. Most days deserve none.
Pick at most one; pick two only if both are major and unrelated.

Allowed categories (never use another one):
{categories}
Indicators an item may be linked to (use these ids only):
{series}
Reply with JSON only, no other text:
{{"picks": [{{"quote": str, "category": id, "title": str, "links": [{{"to": id, "strength": 1 | 2 | 3, "quote": str}}]}}]}}

Rules:
- quote: the item, or a contiguous part of it of at least 40 characters, copied EXACTLY. Never copy from the [context].
- title: one plain Korean line of at most 30 characters saying what happened. No opinion, nothing the item does not say.
- links: only when the item ITSELF says the event moved or affected that indicator (for example "oil prices surge").
  Its quote is the part of the item that says so, copied exactly. strength 3: says it is the direct cause,
  2: one of several causes or a partial effect, 1: names the indicator without stating an effect.
  Do not infer a link from general knowledge. Usually there is none: reply "links": [].
- If nothing fits, reply {{"picks": []}}.

Items:
{items}
"""


def page_name(day: date) -> str:
    """2026-03-01 → 2026_March_1"""
    return f"{day.year}_{day:%B}_{day.day}"


def _clean(s: str) -> str:
    s = _TEMPLATE.sub(lambda m: m.group(1).replace("|", " "), s)  # {{ship|IRIS|Dena}} → IRIS Dena
    s = _WIKILINK.sub(r"\1", _EXTERNAL.sub("", s)).replace("'''", "").replace("''", "")
    return re.sub(r"\s+", " ", s).strip()


def parse_items(wikitext: str) -> list[dict]:
    """날짜 페이지의 위키 글 → 기사 주소가 붙은 줄들: [{"text", "context"(윗줄 제목들), "url", "source"}].
    주소가 없는 줄은 아랫줄의 제목 노릇만 한다."""
    items, stack = [], {}
    for line in _COMMENT.sub("", wikitext).splitlines():
        line = line.strip()
        if line.startswith("'''"):
            stack = {0: _clean(line)}
            continue
        m = re.match(r"(\*+)\s*(.*)", line)
        if not m:
            continue
        depth, rest = len(m.group(1)), m.group(2)
        stack = {k: v for k, v in stack.items() if k < depth}
        link = _EXTERNAL.search(rest)
        text = _clean(rest)
        if link and text:
            source = link.group(2).replace("'", "").strip("() ") or "기사"
            items.append({"text": text, "context": " > ".join(stack[k] for k in sorted(stack)),
                          "url": link.group(1), "source": source})  # fmt: skip
        elif text:
            stack[depth] = text
    return items


def extract(items: list[dict], day: date, llm) -> tuple[list[dict], list[dict]]:
    """(통과, 거절). 통과한 것: {"title", "category", "quote"(그 줄 전체), "url", "source", "links": [{"to", "strength", "quote"}]}.
    거절 이유: bad_category(네 갈래 밖) · quote_not_found(목록에 없는 줄) · no_title · duplicate,
    선은 unknown_series · bad_strength · quote_not_found."""
    if not items:
        return [], []
    answer = llm(PROMPT.format(
        day=day,
        categories="\n".join(f"- {k}: {v}" for k, v in CATEGORIES.items()),
        series="\n".join(f"- {k}: {v}" for k, v in INDICATORS.items()),
        items="\n".join(f"[{i['context']}] {i['text']}" for i in items),
    ))  # fmt: skip
    kept, rejected, used = [], [], set()
    for p in _json(answer).get("picks", []):
        quote, title = p.get("quote") or "", (p.get("title") or "").strip()
        item = next((i for i in items if len(quote.strip()) >= 20 and verify_quote(quote, i["text"])), None)
        if p.get("category") not in CATEGORIES:
            rejected.append({**p, "reason": "bad_category"})
        elif item is None:
            rejected.append({**p, "reason": "quote_not_found"})
        elif not title:
            rejected.append({**p, "reason": "no_title"})
        elif item["text"] in used:
            rejected.append({**p, "reason": "duplicate"})
        else:
            used.add(item["text"])
            links = {}
            for x in p.get("links") or []:
                why = (
                    "unknown_series" if x.get("to") not in INDICATORS
                    else "bad_strength" if x.get("strength") not in (1, 2, 3)
                    else None if verify_quote(x.get("quote") or "", item["text"]) else "quote_not_found"
                )  # fmt: skip
                if why:
                    rejected.append({**x, "reason": why})
                elif x["strength"] > links.get(x["to"], {"strength": 0})["strength"]:
                    links[x["to"]] = {"to": x["to"], "strength": x["strength"], "quote": x["quote"]}
            kept.append({"title": title, "category": p["category"], "quote": item["text"], "url": item["url"],
                         "source": item["source"], "links": list(links.values())})  # fmt: skip
    return kept, rejected


def sync(conn, fetch, llm, today: date, since: date = START) -> dict:
    """since부터 SETTLE일 전까지, 아직 안 읽은 날의 목록을 받아 고른 사건과 선을 넣는다. 두 번 돌려도 늘지 않는다.
    돌려주는 값: {"days", "events", "claims", "rejected"} 새로 읽은 날 수와 들어간 수."""
    n = dict.fromkeys(("days", "events", "claims", "rejected"), 0)
    done = {r["day"] for r in conn.execute("SELECT day FROM news_day")}
    day = since
    while day <= today - timedelta(days=SETTLE):
        if day not in done:
            page = page_name(day)
            body = json.loads(fetch(API.format(page=page)))
            if "parse" in body:  # 그날 페이지가 아직 없으면 다음에 다시 본다
                kept, bad = extract(parse_items(body["parse"]["wikitext"]["*"]), day, llm)
                n["rejected"] += len(bad)
                monday = day - timedelta(days=day.weekday())
                for i, e in enumerate(kept, 1):
                    week = conn.execute(
                        "SELECT count(*) AS n FROM event WHERE key LIKE 'wiki-%%' AND happened BETWEEN %s AND %s",
                        (monday, monday + timedelta(days=6)),
                    ).fetchone()["n"]
                    if week >= WEEK_CAP:
                        n["rejected"] += 1
                        continue
                    key, via = f"wiki-{day}-{i}", PAGE.format(page=page)
                    n["events"] += _add_event(conn, key, "news", day, day, e["title"], e["source"], e["url"])
                    row = conn.execute(
                        "UPDATE event SET quote = %s, via = %s WHERE key = %s RETURNING id", (e["quote"], via, key)
                    ).fetchone()
                    for x in e["links"]:
                        n["claims"] += _add_claim(
                            conn, (row["id"], None), (None, x["to"]), x["strength"], day, x["quote"], True, SOURCE,
                            via, getattr(llm, "model", None),
                        )  # fmt: skip
                conn.execute("INSERT INTO news_day (day, read_at) VALUES (%s, %s)", (day, today))
                conn.commit()
                n["days"] += 1
        day += timedelta(days=1)
    return n

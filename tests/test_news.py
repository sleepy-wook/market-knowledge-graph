"""마일스톤 6: 바깥 사건(B3~B6). Postgres(ONTO_TEST_DSN)가 필요하다.
자료는 위키백과 '오늘의 사건' 2026-03-01~05 페이지를 녹화한 것(앞부분만)과 가짜 AI 답."""

import json
from datetime import date

from conftest import FX, make_llm

from onto import graph, news

TODAY = date(2026, 3, 7)  # 이틀 지난 03-05까지 받는다


def items_of(day: int) -> list[dict]:
    page = json.loads((FX / "news" / f"2026_March_{day}.json").read_text(encoding="utf-8"))
    return news.parse_items(page["parse"]["wikitext"]["*"])


def first_item_llm(link_on: str | None = None):
    """그날 목록의 첫 줄을 고르는 가짜 AI. link_on 날에는 그 줄의 앞 40자를 근거로 브렌트유에 선을 건다."""

    def llm(prompt: str) -> str:
        line = prompt.split("Items:\n", 1)[1].splitlines()[0]
        text = line.split("] ", 1)[1]
        links = [{"to": "brent", "strength": 2, "quote": text[:40]}] if link_on and f"for {link_on} " in prompt else []
        return json.dumps(
            {"picks": [{"quote": text, "category": "conflict", "title": "사건 " + text[:10], "links": links}]}
        )

    return llm


def test_parse_items_keeps_only_lines_with_a_source():
    items = items_of(1)
    assert items[0]["text"].startswith("An Iranian drone strikes the Crowne Plaza Hotel in Manama, Bahrain")
    assert items[0]["source"] == "Egypt Independent" and items[0]["context"].startswith(
        "Armed conflicts and attacks > "
    )
    assert all(i["url"].startswith("https://") and "[" not in i["text"] and "''" not in i["text"] for i in items)
    assert "IRIS Dena" in " ".join(i["text"] for i in items_of(4))  # {{ship|IRIS|Dena}}


def test_b3_picks_need_a_real_line_and_an_allowed_category():
    kept, rejected = news.extract(items_of(1), date(2026, 3, 1), make_llm("news_picks"))
    assert [(e["category"], e["source"], e["links"]) for e in kept] == [("conflict", "Egypt Independent", [])]
    assert kept[0]["quote"].endswith("No casualties are reported.")  # 저장하는 것은 그 줄 전체
    # 갈래 밖 · 목록에 없는 줄 · 줄에 없는 문장으로 건 선 · 목록에 없는 지표
    assert sorted(r["reason"] for r in rejected) == [
        "bad_category",
        "quote_not_found",
        "quote_not_found",
        "unknown_series",
    ]


def test_b4_b6_week_cap_and_no_duplicates(db, fake_fetch):
    n = news.sync(db, fake_fetch, first_item_llm(), TODAY, since=date(2026, 3, 1))
    # 03-01은 일요일(앞 주) 1건, 03-02~05는 한 주: 4건 중 3건만
    assert n == {"days": 5, "events": 4, "claims": 0, "rejected": 1}
    rows = db.execute("SELECT key, source, url, quote, via FROM event ORDER BY key").fetchall()
    assert [r["key"] for r in rows] == [
        "wiki-2026-03-01-1",
        "wiki-2026-03-02-1",
        "wiki-2026-03-03-1",
        "wiki-2026-03-04-1",
    ]
    assert rows[0]["via"] == "https://en.wikipedia.org/wiki/Portal:Current_events/2026_March_1"
    assert rows[0]["source"] == "Egypt Independent" and rows[0]["url"].startswith("https://www.egyptindependent.com/")
    calls = len(fake_fetch.calls)
    again = news.sync(db, fake_fetch, first_item_llm(), TODAY, since=date(2026, 3, 1))
    assert again == {"days": 0, "events": 0, "claims": 0, "rejected": 0} and len(fake_fetch.calls) == calls


def test_b5_no_link_unless_the_line_says_so_and_loose_events_leave_after_30_days(db, fake_fetch):
    db.execute(
        "INSERT INTO series (id, name, unit, source, url) VALUES ('brent', '브렌트유', '달러', 'EIA', 'https://x')"
    )
    db.execute(
        "INSERT INTO observation (series_id, period, value, known) VALUES ('brent', '2026-02-27', 72, '2026-02-27')"
    )
    n = news.sync(db, fake_fetch, first_item_llm(link_on="2026-03-01"), TODAY, since=date(2026, 3, 1))
    assert n["claims"] == 1
    tied, loose = "event:wiki-2026-03-01-1", "event:wiki-2026-03-02-1"

    def at(day: str):
        g = graph.read(db, date.fromisoformat(day), today=date(2026, 12, 4))
        return {x["id"]: x for x in g["nodes"]}, g["links"]

    nodes, links = at("2026-03-20")
    assert nodes[tied]["quote"].startswith("An Iranian drone strikes") and nodes[loose]["via"].endswith("2026_March_2")
    assert [(x["from"], x["kind"], x["verified"], x["source"]) for x in links] == [(tied, "article", True, news.SOURCE)]
    assert links[0]["url"] == nodes[tied]["via"] and links[0]["quote"] == nodes[tied]["quote"][:40]
    nodes, links = at("2026-04-15")  # 선이 없는 사건은 30일 뒤 빠지고, 선이 있는 사건은 남는다
    assert tied in nodes and loose not in nodes and len(links) == 1

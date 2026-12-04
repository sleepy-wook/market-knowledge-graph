"""바깥 사건(위키백과 '오늘의 사건'). Postgres(ONTO_TEST_DSN)가 필요하다.
자료는 2026-03-01~05 페이지(앞부분만)와 2026-11-12 페이지를 녹화한 것, 그리고 가짜 AI 답."""

import json
from datetime import date

from conftest import FX

from onto import graph, news

TODAY = date(2026, 3, 7)  # 이틀 지난 03-05까지 받는다
BRENT = (
    "INSERT INTO series (id, name, unit, source, url) VALUES ('brent', '브렌트유', '달러', 'EIA', 'https://x');"
    "INSERT INTO observation (series_id, period, value, known) VALUES ('brent', '2026-02-27', 72, '2026-02-27')"
)


def items_of(page: str) -> list[dict]:
    body = json.loads((FX / "news" / f"{page}.json").read_text(encoding="utf-8"))
    return news.parse_items(body["parse"]["wikitext"]["*"])


def fake_llm(link_on: str | None = None):
    """경제 구획의 줄은 전부, 그 밖에는 그날 첫 줄을 돌려주는 가짜 AI. link_on 날에는 첫 줄의 앞 40자를 근거로 브렌트유에 선을 건다."""

    def llm(prompt: str) -> str:
        lines = [x.split("] ", 1) for x in prompt.split("Items:\n", 1)[1].splitlines() if "] " in x]
        linked = bool(link_on) and f"for {link_on} " in prompt
        picks = [
            {"quote": text, "title": "사건 " + text[:10],
             "links": [{"to": "brent", "strength": 2, "quote": text[:40]}] if linked and i == 0 else []}
            for i, (ctx, text) in enumerate(lines) if i == 0 or ctx.startswith("[" + news.BUSINESS)
        ]  # fmt: skip
        return json.dumps({"picks": picks})

    return llm


def test_parse_items_keeps_only_lines_with_a_source():
    items = items_of("2026_March_1")
    assert items[0]["text"].startswith("An Iranian drone strikes the Crowne Plaza Hotel in Manama, Bahrain")
    assert items[0]["source"] == "Egypt Independent" and items[0]["context"].startswith(
        "Armed conflicts and attacks > "
    )
    assert all(i["url"].startswith("https://") and "[" not in i["text"] and "''" not in i["text"] for i in items)
    assert "IRIS Dena" in " ".join(i["text"] for i in items_of("2026_March_4"))  # {{ship|IRIS|Dena}}


def test_other_sections_need_a_link_found_in_the_line():
    items = items_of("2026_March_1")
    first, second = items[0]["text"], items[1]["text"]
    answer = {"picks": [
        {"quote": first, "title": "이란 드론, 바레인 호텔 타격",
         "links": [{"to": "brent", "strength": 2, "quote": first[:40]}, {"to": "gold", "strength": 2, "quote": first[:40]},
                   {"to": "cpi", "strength": 3, "quote": "Oil prices surge after the strike."}]},
        {"quote": second, "title": "선이 없는 분쟁 소식", "links": []},
        {"quote": "Iran closes the Strait of Hormuz to all commercial shipping, officials say.", "title": "지어낸 줄"},
    ]}  # fmt: skip
    kept, rejected = news.extract(items, date(2026, 3, 1), lambda prompt: json.dumps(answer))
    assert [(e["source"], [x["to"] for x in e["links"]]) for e in kept] == [("Egypt Independent", ["brent"])]
    assert kept[0]["quote"] == first  # 저장하는 것은 그 줄 전체
    # 경제 구획 밖인데 선이 없음 · 목록에 없는 줄 · 줄에 없는 문장으로 건 선 · 목록에 없는 지표
    assert sorted(r["reason"] for r in rejected) == ["no_link", "quote_not_found", "quote_not_found", "unknown_series"]


def test_business_section_lines_all_come_in_without_a_cap(db, fake_fetch):
    """수용 기준 9: 11-12의 경제 구획 두 줄(젠슨 황 사임 · 방글라데시 의류 공장)이 선 없이도 사건이 된다."""
    n = news.sync(db, fake_fetch, fake_llm(), date(2026, 11, 14), since=date(2026, 11, 12))
    rows = db.execute("SELECT key, quote, via FROM event ORDER BY key").fetchall()
    business = [i for i in items_of("2026_November_12") if i["context"].startswith(news.BUSINESS)]
    assert len(business) == 2 and n == {"days": 1, "events": 2, "claims": 0, "rejected": 1}  # 거절 1: 그날 첫 줄
    assert [r["quote"] for r in rows] == [i["text"] for i in business]
    assert rows[0]["quote"].startswith("Jensen Huang resigns as chief executive officer")
    assert rows[0]["via"].endswith("2026_November_12")

    def ids(day: str) -> set:
        return {x["id"] for x in graph.read(db, date.fromisoformat(day), today=date(2026, 12, 25))["nodes"]}

    assert f"event:{rows[0]['key']}" in ids("2026-11-20")
    assert f"event:{rows[0]['key']}" not in ids("2026-12-20")  # 선이 없는 사건은 30일 뒤 빠진다


def test_sync_reads_each_day_once_and_links_only_what_the_line_says(db, fake_fetch):
    db.execute(BRENT)
    n = news.sync(db, fake_fetch, fake_llm(link_on="2026-03-01"), TODAY, since=date(2026, 3, 1))
    # 03-01 첫 줄(선 있음)과 03-04 경제 구획의 쿠바 정전. 나머지 날의 첫 줄은 선이 없어 빠진다
    assert n == {"days": 5, "events": 2, "claims": 1, "rejected": 4}
    row, cuba = db.execute("SELECT key, source, url, quote, via FROM event ORDER BY key").fetchall()
    assert row["key"] == "wiki-2026-03-01-1" and row["source"] == "Egypt Independent"
    assert cuba["key"] == "wiki-2026-03-04-1" and cuba["quote"].startswith(
        "A major blackout across much of western Cuba"
    )
    assert row["via"] == "https://en.wikipedia.org/wiki/Portal:Current_events/2026_March_1"
    assert row["url"].startswith("https://www.egyptindependent.com/")
    calls = len(fake_fetch.calls)
    again = news.sync(db, fake_fetch, fake_llm(link_on="2026-03-01"), TODAY, since=date(2026, 3, 1))
    assert again == {"days": 0, "events": 0, "claims": 0, "rejected": 0} and len(fake_fetch.calls) == calls

    g = graph.read(db, date(2026, 4, 15), today=date(2026, 12, 4))
    nodes, tied = {x["id"]: x for x in g["nodes"]}, "event:wiki-2026-03-01-1"
    assert nodes[tied]["quote"].startswith("An Iranian drone strikes")
    assert [(x["from"], x["kind"], x["verified"], x["source"]) for x in g["links"]] == [
        (tied, "article", True, news.SOURCE)
    ]
    assert g["links"][0]["url"] == nodes[tied]["via"] and g["links"][0]["quote"] == nodes[tied]["quote"][:40]

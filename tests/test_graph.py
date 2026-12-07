"""마일스톤 5 · 6: 그날의 그래프(A1~A5)와 회사 공시 속보(B1 · B2). Postgres(ONTO_TEST_DSN)가 필요하다.
자료는 2026년치 실제 응답을 녹화한 것(지표 · 연준 성명 7건 · KLAC 공시)과 가짜 AI 답."""

import json
import os
from datetime import date, timedelta

import pytest
from conftest import make_llm
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from onto import flow, graph, ingest
from onto.ingest import add_company
from onto.mcp_server import web_app

SINCE, TODAY = date(2026, 1, 1), date(2026, 12, 3)
NPR = "https://www.npr.org/2026/03/01/nx-s1-5731584/oil-prices-iran-us-israel-attacks-war"
WAR, KLAC, TSM = "event:news-2026-03-01-1", "company:319201", "company:1046179"


@pytest.fixture
def world(db, fake_fetch):
    """이란 공격(손으로) + 지표 · 성명(가짜 AI) + KLAC(10-K는 2026-08-06 제출)."""
    war = flow.add_event(db, "미국 · 이스라엘의 이란 공격", date(2026, 3, 1), NPR, "NPR")
    flow.sync(db, fake_fetch, make_llm("flow_claims"), TODAY, since=SINCE)
    flow.add_claim(db, war, "brent", NPR, "NPR", date(2026, 3, 1))
    stats = add_company(db, "KLAC", fake_fetch, make_llm("customers_good"), date(2026, 11, 1))
    db.commit()
    return stats


def at(db, day: str, filings: bool = False) -> tuple[dict, dict]:
    """그날의 (점, 선). 회사 공시 속보 선은 filings일 때만 넣는다(앞 마일스톤 검사는 그것 없이 센다)."""
    g = graph.read(db, date.fromisoformat(day), today=TODAY)
    links = {(x["from"], x["to"], x["kind"]): x for x in g["links"] if x["kind"] != "filing" or filings}
    return {n["id"]: n for n in g["nodes"]}, links


def test_a1_later_nodes_and_links_are_absent(db, world):
    nodes, links = at(db, "2026-02-15")
    # 공격 전: 사건도, 그 뒤에 말해진 선도 없다. 있는 것은 연준법 선과 1월 성명이 말한 것뿐
    january = {("series:unrate", "fed", "fed"), ("series:cpi", "fed", "fed"), ("fed", "series:policy", "fed")}
    assert WAR not in nodes and not [k for k in links if k[2] not in ("law", "fed")]
    assert {k for k in links if k[2] == "fed"} <= january
    assert nodes["fed"]["title"] == "연준: 동결 (3.50~3.75%)" and "series:brent" in nodes
    for day in ("2026-03-20", "2026-07-01", "2026-12-03"):
        nodes, links = at(db, day)
        assert all(a in nodes and b in nodes for a, b, _ in links)
        assert all(x["stated"] <= date.fromisoformat(day) and x["url"].startswith("https://") for x in links.values())
    nodes, links = at(db, "2026-07-01")  # 10-K(08-06) 전에는 고객 · 영향 선이 없다
    assert KLAC in nodes and TSM not in nodes and not [k for k in links if k[2] in ("customer", "exposure")]


def test_a2_fed_link_lives_only_while_the_latest_statement_says_it(db, world):
    energy = ("series:cpi_energy", "series:cpi", "fed")
    _, june = at(db, "2026-06-20")
    assert june[energy]["strength"] == 2 and june[energy]["quote"].startswith("Inflation remains elevated")
    _, september = at(db, "2026-09-20")  # 9월 성명은 에너지를 말하지 않는다
    assert energy not in september and ("series:cpi", "fed", "fed") in september
    assert at(db, "2026-09-20")[0]["fed"]["title"] == "연준: 인상 (3.75~4.00%)"


def test_a3_score_is_the_formula(db, world):
    nodes, links = at(db, "2026-03-20")
    war = nodes[WAR]
    # 공격 → 브렌트유(손으로, 세기 2, 19일 지남) + 공격 → 연준(03-18 성명의 언급, 세기 1)
    pull = round(2 * (1 - 19 / 365), 3)
    assert links[(WAR, "series:brent", "article")]["pull"] == pull and links[(WAR, "fed", "fed")]["pull"] == 1
    assert war["parts"]["links"] == round((pull + 1) / 9, 3)
    assert war["parts"]["recent"] == round(1 - 2 / 180, 3)  # 마지막 새 사실: 03-18 성명
    assert 0 < war["parts"]["move"] <= 1  # 브렌트유가 공격 뒤 움직인 폭
    for n in nodes.values():
        assert abs(n["score"] - sum(n["parts"].values()) / 3) < 0.001 and 0 <= n["score"] <= 1
    assert nodes[KLAC]["parts"]["move"] == 0  # 회사는 가격을 다루지 않는다
    assert graph.read(db, date(2026, 3, 20), today=TODAY) == graph.read(db, date(2026, 3, 20), today=TODAY)

    # 움직임: 91일 변화가 늘 1인 지표가 하루에 1.5 움직이면 1.5 ÷ (평소 1 × 3) = 0.5
    start = date(2025, 1, 1)
    steady = [[start + timedelta(days=91 * i), float(i)] for i in range(8)]
    asof = start + timedelta(days=91 * 7 + 5)
    assert graph._scale(steady, asof) == 1
    assert graph._move([*steady, [asof, 8.5]], asof - timedelta(days=1), asof, asof) == 0.5
    assert (
        graph._move(steady[:4], start, start + timedelta(days=200), start + timedelta(days=200)) == 0
    )  # 잰 것이 모자람


def test_a4_company_links_need_a_known_target_a_real_quote_and_a_yes(db, world):
    """12-07 수용 3: 10-K 인용 선은 그 지표에 영향받는다는 문장이라고 AI가 판정한 것만. 판정 전 · 답이 깨짐 · 아니오면 숨긴다."""
    assert world["inserted"]["exposures"] == 3 and world["rejected"] == 2  # tariffs(목록 밖) · 지어낸 인용
    assert not [k for k in at(db, "2026-12-03")[1] if k[2] == "exposure"]  # 판정 전
    assert ingest.judge_exposures(db, lambda prompt: "I am not sure.") == 0  # 답이 깨지면 판정 전으로 남는다
    asked = []

    def judge(prompt: str) -> str:
        asked.append(prompt)
        return json.dumps({"affected": "consumer price" not in prompt})  # 물가 인용은 아니라고 답한다

    assert ingest.judge_exposures(db, judge) == 3 and ingest.judge_exposures(db, judge) == 0
    assert {p.split("Indicator: ")[1].split("\n")[0] for p in asked} == {
        flow.MEANING[s] for s in ("policy", "dollar", "cpi")
    }
    nodes, links = at(db, "2026-12-03")
    assert ("series:cpi", KLAC, "exposure") not in links
    rates = links[("series:policy", KLAC, "exposure")]
    assert rates["strength"] == 2 and "rising interest rates" in rates["quote"]
    assert rates["url"].endswith("klac-20260630.htm") and rates["stated"] == date(2026, 8, 6)
    assert ("series:brent", KLAC, "exposure") not in links and ("series:dollar", KLAC, "exposure") in links
    customer = links[(TSM, KLAC, "customer")]
    assert customer["fiscal_year"] == 2026 and nodes[TSM]["type"] == "customer"


def test_a6_unnamed_customers_come_from_the_latest_fiscal_year_only(db, world):
    # 10-K 하나에 3년치 비중이 있다(ANET: 2023 21% · 2024 15% · 2025 26% ...). 이름이 없으면 해마다 다른 점이 되지 않게
    acc = db.execute("SELECT accession FROM relation WHERE cik = 319201 LIMIT 1").fetchone()["accession"]
    for year, share in ((2025, "14%"), (2026, "12%")):
        db.execute(
            "INSERT INTO relation (cik, relation, fiscal_year, share, quote, accession, visibility, extracted_by) "
            "VALUES (319201, 'has_customer', %s, %s, 'q', %s, 'public', 'test')",
            (year, share, acc),
        )
    nodes, links = at(db, "2026-12-03")
    # 녹화한 2026 10-K에도 이름 없는 고객이 하나 있다(approximately 19%)
    assert sorted(k for k in nodes if k.startswith("anon:")) == ["anon:319201:12%", "anon:319201:approximately 19%"]
    assert (TSM, KLAC, "customer") in links  # 이름 있는 고객은 그대로


def test_b1_b2_recent_8k_filings_sit_by_their_company(db, world):
    earnings, vote = (
        "filing:0000319201-26-000032",
        "filing:0001193125-26-451824",
    )  # 10-28 실적(2.02), 11-06 표결 + 기타(5.07, 8.01)
    db.execute("INSERT INTO filing (accession, form, filed, items, document) VALUES "
               "('0000000000-26-000001', '8-K', '2026-11-20', '{5.07,9.01}', 'x.htm')")  # fmt: skip
    db.execute("INSERT INTO filing_company (accession, cik) VALUES ('0000000000-26-000001', 319201)")
    nodes, links = at(db, "2026-12-03", filings=True)
    assert nodes[earnings]["label"] == "KLAC 실적 발표" and nodes[vote]["label"] == "KLAC 기타 중요 사건"
    assert nodes[earnings]["url"].startswith("https://www.sec.gov/Archives/edgar/data/319201/")
    assert links[(earnings, KLAC, "filing")]["stated"] == date(2026, 10, 28)
    assert "filing:0000000000-26-000001" not in nodes  # 표결과 첨부만 있는 공시
    assert {n["date"] for n in nodes.values() if n["type"] == "filing"} == {date(2026, 10, 28), date(2026, 11, 6)}
    nodes, _ = at(db, "2026-10-01", filings=True)  # 그 전으로 당기면 없고, 그때의 90일 안 공시가 보인다
    assert earnings not in nodes and "filing:0000319201-26-000024" in nodes


def test_a5_public_api(db, world):
    web = TestClient(web_app(os.environ["ONTO_TEST_DSN"]))
    data = web.get("/api/graph").json()
    ids = {n["id"] for n in data["nodes"]}
    assert data["links"] and all(x["from"] in ids and x["to"] in ids for x in data["links"])

    def keys(v):
        if isinstance(v, dict):
            return set(v) | {k for x in v.values() for k in keys(x)}
        return {k for x in v for k in keys(x)} if isinstance(v, list) else set()

    assert not keys(data) & {"qty", "shares", "entry", "stop", "target", "reason", "weight", "account", "price"}
    february = web.get("/api/graph?asof=2026-02-15").json()
    assert february["asof"] == "2026-02-15" and len(february["nodes"]) < len(data["nodes"])
    assert web.get("/api/graph?asof=nonsense").status_code == 400


def test_a6_the_fed_act_lines_live_on_every_day(db, world):
    for day in ("2026-02-15", "2026-07-01", "2026-12-03"):
        _, links = at(db, day)
        law = {k: x for k, x in links.items() if k[2] == "law"}
        assert set(law) == {(f"series:{s}", "fed", "law") for s in ("unrate", "cpi", "y10")}
        assert all(x["pull"] == 2 and x["source"] == "연준법" for x in law.values())  # 흐려지지 않는다


def test_a7_a_linked_news_event_leaves_after_120_days_with_its_lines(db, world):
    # 공격(03-01)은 선이 있어도 120일 뒤(06-29)에는 지도에서 빠진다: 봄의 사건이 겨울 지도를 차지하지 않게
    nodes, links = at(db, "2026-06-28")
    assert WAR in nodes and (WAR, "series:brent", "article") in links
    nodes, links = at(db, "2026-06-29")
    assert WAR not in nodes and not [k for k in links if WAR in k[:2]]


def a_story(db, lead: str, opened: str, counts: dict[str, int], base: int = 9, tied=None, more=None) -> str:
    """이야기 하나: 낱말 lead, 생긴 날, 날마다 센 건수(줄도 그날마다 하나). tied · more는 줄마다 같은 것(없으면 판정 전)."""
    sid = db.execute(
        "INSERT INTO story (lead, terms, opened, base) VALUES (%s, %s, %s, %s) RETURNING id",
        (lead, [lead], opened, base),
    ).fetchone()["id"]
    for day, n in counts.items():
        db.execute("INSERT INTO term_day (term, day, n) VALUES (%s, %s, %s)", (lead, day, n))
        db.execute(
            "INSERT INTO story_line (story_id, day, title, headline, source, url, n, tied, more) "
            "VALUES (%s, %s, %s, %s, 'x.com', %s, %s, %s, %s)",
            (sid, day, f"{lead} 이야기", f"{lead.title()} news", f"https://x.com/{lead}/{day}", n,
             None if tied is None else Jsonb(tied), None if more is None else Jsonb(more)),
        )  # fmt: skip
    return f"story:{sid}"


def test_a8_a_story_tied_to_an_indicator_that_moved_this_week_goes_on_top(db, world):
    btc = a_story(db, "bitcoin", "2026-12-02", {"2026-12-02": 20, "2026-12-03": 30}, tied={"series:btc": 0})
    big = a_story(db, "openai", "2026-12-01", {"2026-12-02": 90}, tied={})  # 더 크게 튀었지만 이어진 지표가 없다
    old = a_story(
        db, "crypto", "2026-11-20", {"2026-11-25": 30}, base=4, tied={"series:btc": 0}
    )  # 지난 7일 제목이 없다
    nodes, links = at(db, "2026-12-03")
    week = nodes["series:btc"]["week"]
    # 11-26 60,665.63 → 12-03 52,950.06(녹화한 FRED 값): 평소 7일 움직임의 1.5배를 넘는다
    assert week["change"] == -7715.57 and week["pct"] == -12.7 and week["move"] >= graph.MOVED
    tie = links[(btc, "series:btc", "story")]  # 인용은 가장 최근 줄에서 AI가 고른 제목
    assert (tie["quote"], tie["stated"], tie["url"]) == (
        "Bitcoin news",
        date(2026, 12, 3),
        "https://x.com/bitcoin/2026-12-03",
    )
    assert (nodes[btc]["top"], nodes[btc]["moved"], nodes[btc]["moved_by"]) == (True, week["move"], "series:btc")
    assert nodes[big]["peak"] > nodes[btc]["peak"] and not nodes[big]["top"] and nodes[big]["moved"] == 0
    assert (old, "series:btc", "story") in links and not nodes[old]["top"] and nodes[old]["peak"] == 0
    assert nodes["series:cpi"]["week"] is None  # 월간 지표는 7일 움직임을 재지 않는다
    assert nodes["series:y2"]["week"]["pct"] is None  # 단위가 %인 지표는 %p(변화)만


def test_a8_every_indicator_spark_ends_at_its_value(db, world):
    # 1년 값을 앞에서부터 듬성듬성 골라 비트코인 그래프가 12-03에서 끝났고, AI가 그 값을 지금 값으로 읽었다
    nodes, _ = at(db, "2026-12-03")
    sparks = {k: n["spark"][-1][1] for k, n in nodes.items() if n["type"] == "indicator"}
    assert sparks == {k: nodes[k]["value"] for k in sparks} and len(sparks) >= 9


def test_a10_only_stories_with_news_this_week_or_loud_words_are_now(db, world):
    fresh = a_story(db, "openai", "2026-11-01", {"2026-11-01": 30, "2026-12-01": 40})  # 12-01에 새 소식
    db.execute("UPDATE story_line SET title = '첫 소식' WHERE day = '2026-11-01'")
    loud = a_story(db, "nvidia", "2026-11-10", {"2026-11-10": 20}, base=4)  # 새 소식은 없지만 낱말이 평소의 10배
    quiet = a_story(db, "disney", "2026-11-17", {"2026-11-17": 20}, base=4)  # 새 소식 없고 평소의 2배
    stale = a_story(
        db, "btc", "2026-11-15", {"2026-11-15": 20}, base=4, tied={"series:btc": 0}
    )  # 비트코인이 크게 움직였어도 조용한 이야기
    db.cursor().executemany("INSERT INTO term_day (term, day, n) VALUES (%s, %s, %s)",
                            [("nvidia", "2026-12-02", 50), ("disney", "2026-12-01", 10), ("btc", "2026-12-02", 10)])  # fmt: skip
    nodes, _ = at(db, "2026-12-03")
    assert (nodes[fresh]["now"], nodes[fresh]["label"], nodes[fresh]["last"]) == (
        True,
        "openai 이야기",
        date(2026, 12, 1),
    )
    assert nodes[loud]["now"] and nodes[loud]["peak"] == 10
    assert not nodes[quiet]["now"] and nodes[quiet]["peak"] == 2 and nodes[quiet]["last"] == date(2026, 11, 17)
    assert nodes["series:btc"]["week"]["move"] >= graph.MOVED and not nodes[stale]["now"] and not nodes[stale]["top"]


def test_a11_a_story_is_tied_by_the_headline_the_judge_picked(db, world):
    """12-07 수용 2 · 5: 선의 인용은 AI가 고른 제목(대표가 아니어도 줄의 제목 셋 중 하나). 범위 밖 번호 · 빈 판정 · 판정 전이면 선이 없다
    (제목에 crypto · bitcoin 낱말이 있어도)."""
    more = [{"headline": "Bitcoin drops below $50,000", "source": "cnbc.com", "url": "https://cnbc.com/btc"}]
    picked = a_story(db, "encryption", "2026-12-03", {"2026-12-03": 30}, more=more, tied={"series:btc": 1, "fed": 2})
    said_no = a_story(db, "crypto", "2026-12-03", {"2026-12-03": 30}, tied={})
    not_yet = a_story(db, "bitcoin", "2026-12-03", {"2026-12-03": 30})
    nodes, links = at(db, "2026-12-03")
    x = links[(picked, "series:btc", "story")]
    assert (x["quote"], x["source"], x["url"]) == ("Bitcoin drops below $50,000", "cnbc.com", "https://cnbc.com/btc")
    assert (picked, "fed", "story") not in links and "fed" in nodes  # 줄의 제목은 둘뿐이라 3번은 버린다
    assert not [k for k in links if k[0] in (said_no, not_yet)]
    assert nodes[picked]["lines"][0]["more"] == more  # 패널 · 문답 도구에도 더 고른 제목이 나간다


def test_a9_only_the_schedule_of_the_next_seven_days_is_on_the_map(db, world):
    db.execute("DELETE FROM upcoming")
    db.execute("INSERT INTO upcoming (kind, day, title, url) VALUES ('fomc', '2026-12-09', 'FOMC 결정', %s)",
               (flow.FOMC_CALENDAR,))  # fmt: skip
    soon = lambda day: graph.read(db, date.fromisoformat(day), today=TODAY)["upcoming"]
    assert soon("2026-12-03") == [
        {"kind": "fomc", "day": date(2026, 12, 9), "title": "FOMC 결정", "url": flow.FOMC_CALENDAR}
    ]
    assert soon("2026-12-01") == []  # 8일 뒤는 아직
    assert soon("2026-12-09")[0]["day"] == date(2026, 12, 9)  # 그날도 실린다

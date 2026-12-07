"""원인 사슬 자료: 날짜 기준 읽기 · 성명에서 주장 뽑기. Postgres(ONTO_TEST_DSN)가 필요하다.
자료는 2026년치 실제 응답을 녹화한 것(FRED CSV · 발표 일정 · 연준 성명 7건 · 연준법 2A조 쪽)."""

from datetime import date
from decimal import Decimal

import pytest
from conftest import make_llm

from onto import flow

SINCE, TODAY = date(2026, 1, 1), date(2026, 12, 3)
EVER = date(1900, 1, 1)
NPR = "https://www.npr.org/2026/03/01/nx-s1-5731584/oil-prices-iran-us-israel-attacks-war"


@pytest.fixture
def chain(db, fake_fetch):
    war = flow.add_event(db, "미국 · 이스라엘의 이란 공격", date(2026, 3, 1), NPR, "NPR")
    stats = flow.sync(db, fake_fetch, make_llm("flow_claims"), TODAY, since=SINCE)
    flow.add_claim(db, war, "brent", NPR, "NPR", date(2026, 3, 1))
    db.commit()
    return stats


def test_parsers():
    assert flow.parse_decision(
        "decided to raise the target range for the federal funds rate by 1/4 percentage point to 3-3/4 to 4 percent"
    )[1:] == (3.75, 4)
    assert flow.parse_decision(
        "the Committee decided to maintain the target range for the federal funds rate at 3‑1/2 to 3‑3/4 percent."
    ) == ("동결", 3.5, 3.75)
    assert (
        flow.parse_decision(
            "decided to lower the target range for the federal funds rate by 1/2 percentage point to 4-3/4 to 5 percent"
        )[0]
        == "인하"
    )
    assert flow.parse_decision("no decision here") is None
    listing = "Name  Real Time Start\nCPI  1949-03-24  2026-11-10\n\n2022-02-08\n2022-02-10\n"
    assert flow.parse_release_days(listing) == [date(2022, 2, 8), date(2022, 2, 10)]


def test_c1_later_facts_are_absent_as_of_a_date(db, chain):
    april = flow.read(db, asof=date(2026, 4, 15), since=SINCE)
    keys = {e["key"] for e in april["events"]}
    assert {"news-2026-03-01-1", "fomc-2026-03-18", "cpi-2026-03"} <= keys
    assert not {"fomc-2026-06-17", "fomc-2026-09-16", "cpi-2026-04"} & keys
    assert all(e["known"] <= date(2026, 4, 15) for e in april["events"])
    assert all(c["stated"] <= date(2026, 4, 15) for c in april["claims"])
    assert all(p[0] <= date(2026, 4, 15) for s in april["series"] for p in s["points"])
    full = flow.read(db, since=SINCE)
    assert "fomc-2026-09-16" in {e["key"] for e in full["events"]}
    hike = next(e for e in full["events"] if e["key"] == "fomc-2026-09-16")
    assert hike["title"] == "연준: 인상 (3.75~4.00%)" and hike["series"] == "policy"
    assert len(full["claims"]) > len(april["claims"])


def test_c2_march_cpi_appears_on_its_release_day(db, chain):
    def cpi_points(day):
        return next(s for s in flow.read(db, asof=day, since=SINCE)["series"] if s["id"] == "cpi")["points"]

    before, after = cpi_points(date(2026, 4, 9)), cpi_points(date(2026, 4, 10))
    assert len(after) == len(before) + 1 and after[-1][0] == date(2026, 4, 10)
    assert str(after[-1][1]) == "3.3"  # BLS 발표: 3월 전년 대비 3.3%
    march = next(e for e in flow.read(db, since=SINCE)["events"] if e["key"] == "cpi-2026-03")
    assert march["known"] == date(2026, 4, 10) and "전월 대비 +0.9%" in march["title"]
    assert march["url"] == "https://www.bls.gov/news.release/archives/cpi_04102026.htm"


def test_c4_a_cpi_release_with_a_missing_month_is_still_an_event(db, chain):
    # 2025-10 값은 셧다운으로 발표되지 않았다(녹화한 FRED 자료 그대로) → 2026-10은 1년 전 값이 없다
    october = next(e for e in flow.read(db, since=SINCE)["events"] if e["key"] == "cpi-2026-10")
    assert october["title"] == "10월 소비자물가: 전월 대비 +0.4% (1년 전 값이 없음)"
    assert october["known"] == date(2026, 11, 10)
    nov = date(2025, 11, 1)
    assert flow.cpi_title(nov, Decimal(110), None, Decimal(100)) == "11월 소비자물가: 전년 대비 +10.0% (전월 값이 없음)"
    assert flow.cpi_title(nov, Decimal(110), None, None) == "11월 소비자물가 발표 (전월 · 1년 전 값이 없음)"


def test_c6_bitcoin_comes_daily_from_fred_with_its_source(db, chain):
    s = db.execute("SELECT name, unit, source FROM series WHERE id = 'btc'").fetchone()
    assert (s["name"], s["unit"], s["source"]) == ("비트코인", "달러", "Coinbase")  # 출처 표기가 FRED의 조건
    btc = next(x for x in flow.read(db, since=SINCE)["series"] if x["id"] == "btc")
    assert btc["points"][-1] == [date(2026, 12, 5), Decimal("43063.24")]  # 일간: 그날 알려진다


def test_c5_a_fed_release_without_a_rate_decision_is_not_a_meeting(db, fake_fetch):
    other = flow.FOMC_URL.format(ymd="20260822")  # 예: 2025-08-22 장기 목표 · 정책 전략 성명 개정 발표

    def fetch(url):
        if url == other:
            return b"<html><p>The Committee approved updates to its Statement on Longer-Run Goals.</p></html>"
        body = fake_fetch(url)
        link = b'<a href="/newsevents/pressreleases/monetary20260822a.htm">Statement</a>'
        return body + link if url == flow.FOMC_CALENDAR else body

    flow.sync(db, fetch, None, TODAY, since=SINCE)
    keys = {r["key"] for r in db.execute("SELECT key FROM event WHERE kind = 'fomc'")}
    assert "fomc-2026-08-22" not in keys and "fomc-2026-10-28" in keys


def test_c3_only_quotes_found_in_the_source_between_known_points(db, chain):
    claims = flow.read(db, since=SINCE)["claims"]
    got = {
        (c["from"], c["to"], c["kind"], c["stated"]) for c in claims if c["by"] != "rule"
    }  # 코드가 만든 선은 아래 d 검사가 본다
    assert got == {
        ("series:cpi_energy", "series:cpi", "cause", date(2026, 6, 17)),
        ("series:cpi_energy", "series:cpi", "cause", date(2026, 7, 29)),  # 7월 성명도 같은 문장을 다시 썼다
        ("series:cpi", "event:fomc-2026-09-16", "cause", date(2026, 9, 16)),
        ("event:news-2026-03-01-1", "event:fomc-2026-03-18", "mention", date(2026, 3, 18)),
        ("event:news-2026-03-01-1", "series:brent", "cause", date(2026, 3, 1)),
    }
    assert chain["claims"] == 4 and chain["rejected"] == 7 * 5 - 4  # 성명 7건 × 답 5줄 중 4줄만 통과
    energy = next(c for c in claims if c["from"] == "series:cpi_energy" and c["stated"] == date(2026, 6, 17))
    assert (
        energy["verified"] and "including energy" in energy["quote"] and energy["url"].endswith("monetary20260617a.htm")
    )
    manual = next(c for c in claims if c["to"] == "series:brent")
    assert manual["verified"] is False and manual["quote"] is None and manual["source"] == "NPR"


def test_sync_twice_adds_nothing(db, chain, fake_fetch):
    again = flow.sync(db, fake_fetch, make_llm("flow_claims"), TODAY, since=SINCE)
    assert again == {"observations": 0, "events": 0, "claims": 0, "rejected": 0, "rules": 0}


def meeting(month, days):
    """연준 일정 페이지의 회의 한 칸(실제 페이지 모양 그대로)."""
    return (f'<div class="row fomc-meeting" "><div class="fomc-meeting__month col-xs-5"><strong>{month}</strong></div>\n'
            f'  <div class="fomc-meeting__date col-xs-4">{days}</div></div>')  # fmt: skip


CALENDAR = (
    '<h4><a id="45694">2027 FOMC Meetings</a></h4>' + meeting("Jan/Feb", "31-1") + meeting("March", "16-17*")
    + '<h4><a id="42828">2026 FOMC Meetings</a></h4>' + meeting("October", "27-28")
    + meeting("November", "22 (notation vote)") + meeting("December", "8-9*")
)  # fmt: skip


def test_u1_upcoming_decision_days(db, chain, fake_fetch):
    assert flow.parse_upcoming(CALENDAR, date(2026, 12, 3)) == [date(2026, 12, 9), date(2027, 2, 1), date(2027, 3, 17)]
    fetch = lambda url: CALENDAR.encode() if url == flow.FOMC_CALENDAR else fake_fetch(url)
    for _ in range(2):  # 두 번 돌려도 줄이 늘지 않는다
        flow.sync(db, fetch, None, date(2026, 12, 3), since=SINCE)
        rows = db.execute("SELECT kind, day, url FROM upcoming ORDER BY day").fetchall()
        assert [(r["kind"], r["day"]) for r in rows] == [
            ("fomc", date(2026, 12, 9)), ("fomc", date(2027, 2, 1)), ("fomc", date(2027, 3, 17)),
        ]  # fmt: skip
    assert rows[0]["url"] == flow.FOMC_CALENDAR


def test_manual_entries_are_checked(db, chain):
    with pytest.raises(ValueError):
        flow.add_claim(db, "brent", "rate_hike_cycle", NPR, "NPR", TODAY)  # 없는 점으로는 못 잇는다
    with pytest.raises(ValueError):
        flow.add_claim(db, "brent", "brent", NPR, "NPR", TODAY)
    with pytest.raises(ValueError):
        flow.add_event(db, "링크 없는 사건", TODAY, "npr.org", "NPR")
    assert (
        flow.add_claim(db, "news-2026-03-01-1", "brent", NPR, "NPR", date(2026, 3, 1)) is False
    )  # 같은 출처의 같은 주장


MINUTES_URL = "https://www.federalreserve.gov/monetarypolicy/fomcminutes20261028.htm"


@pytest.fixture
def minutes(db, chain, fake_fetch):
    llm = make_llm("minutes_claims")
    stats = flow.read_minutes(db, fake_fetch, llm, TODAY, since=SINCE)
    return stats, llm


def from_minutes(db, asof=None) -> set:
    claims = flow.read(db, asof=asof, since=SINCE)["claims"]
    return {(c["from"], c["to"], c["kind"], c["stated"], c["url"]) for c in claims if c["source"] == "연준 의사록"}


def test_m1_minutes_listing_gives_url_and_release_day(fake_fetch):
    got = flow.parse_minutes(fake_fetch(flow.FOMC_CALENDAR).decode("utf-8"))
    assert got == {date(2026, 10, 28): (MINUTES_URL, date(2026, 11, 18))}  # 9월 의사록은 발표일이 없어 빠진다


def test_m2_minutes_claims_carry_the_minutes_link_and_release_day(db, minutes):
    stats, llm = minutes
    assert from_minutes(db) == {
        ("series:y2", "series:dollar", "cause", date(2026, 11, 18), MINUTES_URL),
        ("series:unrate", "event:fomc-2026-10-28", "mention", date(2026, 11, 18), MINUTES_URL),  # decision = 그 회의
    }
    # 원문에 없는 인용 · 없는 점 · 발표 전 180일 밖의 뉴스(3월 1일)는 버린다
    assert stats == {"minutes": 1, "claims": 2, "rejected": 3}
    assert "- dollar:" in llm.prompts[0] and "- y10:" in llm.prompts[0] and "news-2026-03-01-1" not in llm.prompts[0]
    assert "Skip to main content" not in llm.prompts[0] and "Last Update" not in llm.prompts[0]  # 본문만 보낸다


def test_m3_minutes_are_read_once(db, minutes, fake_fetch):
    _, llm = minutes
    before = len(fake_fetch.calls)
    again = flow.read_minutes(db, fake_fetch, llm, TODAY, since=SINCE)
    assert again == {"minutes": 0, "claims": 0, "rejected": 0} and len(llm.prompts) == 1
    assert MINUTES_URL not in fake_fetch.calls[before:]


def test_m4_minutes_with_no_link_are_not_read_again(db, chain, fake_fetch):
    calls = []

    def nothing(prompt):
        calls.append(prompt)
        return '{"claims": []}'

    assert flow.read_minutes(db, fake_fetch, nothing, TODAY, since=SINCE) == {"minutes": 1, "claims": 0, "rejected": 0}
    flow.read_minutes(db, fake_fetch, nothing, TODAY, since=SINCE)
    assert len(calls) == 1


def test_m5_minutes_claims_appear_on_the_release_day(db, minutes):
    assert not from_minutes(db, asof=date(2026, 11, 17))
    assert len(from_minutes(db, asof=date(2026, 11, 18))) == 2


def rules(db) -> dict:
    """코드가 만든 선: (from, to) → 주장"""
    return {(c["from"], c["to"]): c for c in flow.read(db, since=EVER)["claims"] if c["by"] == "rule"}


def test_d1_the_fed_act_ties_three_indicators_only_when_its_text_says_so(db, chain, fake_fetch):
    law = {k: c for k, c in rules(db).items() if c["url"] == flow.LAW_URL}
    assert set(law) == {(f"series:{s}", "event:law-2a") for s in ("unrate", "cpi", "y10")}
    for c in law.values():
        assert c["verified"] and c["source"] == "연준법" and c["stated"] == date(2000, 12, 27)
        assert "maximum employment, stable prices, and moderate long-term interest rates" in c["quote"]

    # 조문이 바뀌어 인용문이 원문에 없으면 넣지 않는다
    db.execute("DELETE FROM claim WHERE url = %s", (flow.LAW_URL,))

    def changed(url):
        body = fake_fetch(url)
        return body.replace(b"moderate long-term interest rates", b"something else") if url == flow.LAW_URL else body

    flow.sync(db, changed, make_llm("flow_claims"), TODAY, since=SINCE)
    assert not [c for c in rules(db).values() if c["url"] == flow.LAW_URL]


def test_d2_each_statement_ties_the_fed_to_the_policy_rate_by_its_decision(db, chain):
    days = ["2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28"]
    got = rules(db)
    for day in days:
        c = got[(f"event:fomc-{day}", "series:policy")]
        assert c["kind"] == "cause" and c["strength"] == 3 and c["verified"] and "decided to" in c["quote"]
        assert "vote:" not in c["quote"] and "-->" not in c["quote"]  # 결정 문장 하나만
    assert "decided to raise" in got[("event:fomc-2026-09-16", "series:policy")]["quote"]


def test_d3_a_statement_naming_an_indicator_ties_it_as_a_mention(db, chain):
    c = rules(db)[("series:unrate", "event:fomc-2026-10-28")]
    assert c["kind"] == "mention" and c["strength"] == 1 and c["stated"] == date(2026, 10, 28)
    assert c["quote"] == "Job gains have kept pace with the workforce, and the unemployment rate has changed little."
    # AI가 원인으로 뽑은 선이 있으면 그쪽을 남긴다(9월 성명의 물가)
    assert ("series:cpi", "event:fomc-2026-09-16") not in rules(db)


def test_d4_no_line_without_the_word(db, chain):
    froms = {(a, b) for a, b in rules(db)}
    assert not [x for x in froms if x[0] in ("series:y2", "series:dollar")]
    assert ("series:cpi_energy", "event:fomc-2026-10-28") not in froms  # 10월 성명은 에너지를 말하지 않는다
    assert ("series:cpi_energy", "event:fomc-2026-04-29") in froms  # 4월 성명은 말한다

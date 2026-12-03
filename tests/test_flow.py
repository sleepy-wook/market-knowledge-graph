"""마일스톤 4: 원인 사슬 타임라인(C1~C5). Postgres(ONTO_TEST_DSN)가 필요하다.
자료는 2026년치 실제 응답을 녹화한 것(FRED CSV · 발표 일정 · 연준 성명 7건)."""

import os
from datetime import date

import pytest
from conftest import make_llm
from starlette.testclient import TestClient

from onto import flow
from onto.mcp_server import web_app

SINCE, TODAY = date(2026, 1, 1), date(2026, 12, 3)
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


def test_c3_only_quotes_found_in_the_source_between_known_points(db, chain):
    claims = flow.read(db, since=SINCE)["claims"]
    got = {(c["from"], c["to"], c["kind"], c["stated"]) for c in claims}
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
    assert again == {"observations": 0, "events": 0, "claims": 0, "rejected": 0}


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


def test_c4_c5_public_api(db, chain):
    web = TestClient(web_app(os.environ["ONTO_TEST_DSN"]))
    r = web.get("/api/flow")
    data = r.json()
    ends = {"series:" + s["id"] for s in data["series"]} | {"event:" + e["key"] for e in data["events"]}
    assert data["claims"] and all(c["from"] in ends and c["to"] in ends for c in data["claims"])
    assert all(c["url"].startswith("https://") and c["source"] for c in data["claims"])
    assert all(e["url"].startswith("https://") for e in data["events"])

    def keys(v):
        if isinstance(v, dict):
            return set(v) | {k for x in v.values() for k in keys(x)}
        return {k for x in v for k in keys(x)} if isinstance(v, list) else set()

    assert not keys(data) & {"qty", "shares", "entry", "stop", "target", "reason", "weight", "account"}
    april = web.get("/api/flow?asof=2026-04-15").json()
    assert len(april["events"]) < len(data["events"]) and web.get("/api/flow?asof=nonsense").status_code == 400

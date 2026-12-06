"""크론 결과 기록과 매일 점검(onto check). Postgres(ONTO_TEST_DSN)가 필요하다."""

import os
from datetime import date, datetime, time

import pytest
from starlette.testclient import TestClient

from onto import flow, health
from onto.mcp_server import web_app

TUE, MON = date(2026, 12, 8), date(2026, 12, 7)  # sync-kis는 화~토만 돈다


def runs(db, day=TUE) -> dict:
    return {
        r["job"]: (r["ok"], r["note"]) for r in db.execute("SELECT job, ok, note FROM job_run WHERE day = %s", (day,))
    }


def test_h1_a_job_leaves_ok_or_its_error_and_the_error_still_goes_up(db):
    dsn = os.environ["ONTO_TEST_DSN"]
    with health.recorded(dsn, "flow-sync", TUE) as out:
        out["note"] = "{'observations': 1}"
    with pytest.raises(RuntimeError), health.recorded(dsn, "story-sync", TUE):
        raise RuntimeError("GDELT 503")
    with pytest.raises(SystemExit), health.recorded(dsn, "refresh", TUE):
        raise SystemExit(1)
    assert runs(db) == {
        "flow-sync": (True, "{'observations': 1}"),
        "story-sync": (False, "RuntimeError: GDELT 503"),
        "refresh": (False, "SystemExit: 1"),
    }
    with health.recorded(dsn, "story-sync", TUE):  # 같은 날 다시 돌면 마지막 것으로
        pass
    assert runs(db)["story-sync"] == (True, None)


@pytest.fixture
def world(db, fake_fetch):
    """지표 · 물가 발표 · 성명(녹화 자료)과, 화요일에 돌아야 할 작업이 모두 잘 끝난 기록."""
    flow.sync(db, fake_fetch, None, date(2026, 12, 3), since=date(2026, 1, 1))
    for job in health.JOBS:
        health.save(db, job, TUE, True)
    db.commit()


def test_h2_nothing_wrong_means_no_lines(db, world):
    assert health.check(db, TUE) == []


def test_h3_check_finds_missed_and_failed_jobs_and_broken_data(db, world):
    db.execute("DELETE FROM job_run WHERE job = 'ask'")
    health.save(db, "story-sync", TUE, False, "RuntimeError: GDELT 503")
    db.execute("DELETE FROM event WHERE key = 'cpi-2026-09'")
    db.execute("INSERT INTO event (key, kind, happened, known, title, source, url) VALUES "
               "('fomc-2026-08-22', 'fomc', '2026-08-22', '2026-08-22', '연준 성명', '연준', 'https://x')")  # fmt: skip
    db.execute("DELETE FROM observation WHERE series_id = 'brent' AND known > '2026-11-20'")
    last = db.execute("SELECT max(known) AS d FROM observation WHERE series_id = 'brent'").fetchone()["d"]
    assert health.check(db, TUE) == [
        "story-sync 실패",
        "ask 기록 없음",
        "물가 발표 사건 없음: 2026-09",
        "금리 결정이 아닌 FOMC 사건: 2026-08-22",
        f"오래 안 바뀐 지표: 브렌트유 (마지막 {last:%m.%d})",
    ]
    db.execute("DELETE FROM job_run WHERE job = 'sync-kis'")
    assert not [x for x in health.check(db, MON) if "sync-kis" in x]  # 월요일에는 sync-kis가 돌지 않는다
    assert "sync-kis 기록 없음" in health.check(db, TUE)


def test_h4_plans_page_shows_only_the_check_lines(db):
    early, late = datetime.combine(TUE, time(7, 49)), datetime.combine(TUE, time(7, 50))
    assert health.today(db, early) is None  # 07:40 점검이 돌 틈을 준다
    assert health.today(db, late) == {"day": TUE, "problems": ["07:40 점검이 돌지 않음"]}  # 점검이 멈춘 것 ≠ 문제 없음
    health.save(db, "check", TUE, True, "story-sync 실패\nask 기록 없음")
    assert health.today(db, late) == {"day": TUE, "problems": ["story-sync 실패", "ask 기록 없음"]}
    health.save(db, "check", TUE, True, None)
    assert health.today(db, early) == {"day": TUE, "problems": []}
    health.save(db, "check", TUE, False, "OperationalError: password=... host=...")  # 점검이 죽으면 원문은 숨긴다
    assert health.today(db, late) == {"day": TUE, "problems": ["점검이 끝까지 돌지 못함"]}
    health.save(db, "check", date.today(), True, "ask 기록 없음")
    db.commit()
    web = TestClient(web_app(os.environ["ONTO_TEST_DSN"]))
    assert web.get("/api/plans").json()["health"] == {"day": str(date.today()), "problems": ["ask 기록 없음"]}

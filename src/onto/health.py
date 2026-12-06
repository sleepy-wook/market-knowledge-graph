"""크론 결과 기록(recorded)과 매일 점검(check, `onto check`). AI를 쓰지 않는다.
점검은 바깥 자료가 바뀌어 생기는 일을 잡는다(예: 셧다운으로 빈 물가 달, 결정이 아닌 연준 발표). 코드 실수는 테스트가 막는다.
점검 줄은 코드가 만든 말뿐이라 /plans 맨 아래에 그대로 나간다. 작업의 오류 원문은 job_run에만 남는다."""

import sys
from contextlib import contextmanager
from datetime import date, datetime, time

from onto import flow

_EVERY_DAY = frozenset(range(7))
# 서버 crontab과 같게: date.weekday() 숫자(월 0 … 일 6). sync-kis는 화~토(미국 장 다음 날 아침)만 돈다
JOBS = {
    "flow-sync": _EVERY_DAY,
    "minutes-sync": _EVERY_DAY,
    "news-sync": _EVERY_DAY,
    "story-sync": _EVERY_DAY,
    "sync-kis": frozenset(range(1, 6)),
    "refresh": _EVERY_DAY,
    "ask": _EVERY_DAY,
}
CHECK = "check"
# 이만큼(날) 새 값이 없으면 오래됨. 일간: 달러 지수는 1주 늦게 나온다 · 월간: 다음 달 발표까지 한 달 남짓
STALE_DAYS = {"daily": 14, "monthly": 50}
BROKEN = "점검이 끝까지 돌지 못함"
MISSING = "07:40 점검이 돌지 않음"  # 화면에는 "오늘 점검: " 뒤에 붙는다
CHECK_BY = time(7, 50)  # 크론의 check는 07:40, 10분 틈


def save(conn, job: str, day: date, ok: bool, note: str | None = None) -> None:
    """작업 · 날짜마다 마지막 결과 한 줄(같은 날 다시 돌면 덮어쓴다)."""
    conn.execute(
        "INSERT INTO job_run (job, day, ok, note) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (job, day) DO UPDATE SET ok = EXCLUDED.ok, note = EXCLUDED.note, at = now()",
        (job, day, ok, note),
    )


def _write(dsn: str | None, job: str, day: date, ok: bool, note: str | None) -> None:
    """따로 연결해서 쓴다(일하던 연결은 실패한 트랜잭션일 수 있다). 기록이 안 돼도 일의 결과는 바꾸지 않는다."""
    from onto.db import connect

    if not dsn:
        return
    try:
        with connect(dsn) as conn:
            save(conn, job, day, ok, note)
    except Exception as e:  # noqa: BLE001
        print(f"job_run 기록 실패({type(e).__name__})", file=sys.stderr)


@contextmanager
def recorded(dsn: str | None, job: str, day: date):
    """with 안의 일이 끝나면 성공(out["note"]) · 실패(오류 원문)를 job_run에 남긴다. 오류는 그대로 올라간다."""
    out: dict = {"note": None}
    try:
        yield out
    except BaseException as e:
        if isinstance(e, SystemExit) and e.code in (0, None):
            _write(dsn, job, day, True, out["note"])
        else:
            _write(dsn, job, day, False, f"{type(e).__name__}: {e}"[:500])
        raise
    _write(dsn, job, day, True, out["note"])


def check(conn, today: date) -> list[str]:
    """오늘 점검: 안 돈 · 실패한 작업, 값은 있는데 빠진 물가 발표 사건, 금리 결정이 아닌 FOMC 사건, 오래 안 바뀐 지표."""
    lines = []
    ran = {r["job"]: r["ok"] for r in conn.execute("SELECT job, ok FROM job_run WHERE day = %s", (today,))}
    for job, days in JOBS.items():
        if today.weekday() in days and not ran.get(job):
            lines.append(f"{job} 실패" if job in ran else f"{job} 기록 없음")

    # 물가: 첫 발표 사건 뒤로는 알려진 값마다 사건이 있어야 한다
    keys = {r["key"] for r in conn.execute("SELECT key FROM event WHERE kind = 'cpi'")}
    periods = [
        r["period"]
        for r in conn.execute(
            "SELECT period FROM observation WHERE series_id = 'cpi' AND known <= %s ORDER BY period", (today,)
        )
    ]
    has = [p for p in periods if f"cpi-{p:%Y-%m}" in keys]
    lines += [f"물가 발표 사건 없음: {p:%Y-%m}" for p in periods if has and p > has[0] and f"cpi-{p:%Y-%m}" not in keys]

    lines += [
        f"금리 결정이 아닌 FOMC 사건: {r['happened']}"
        for r in conn.execute(
            "SELECT happened FROM event WHERE kind = 'fomc' AND title NOT LIKE '연준: %' ORDER BY happened"
        )
    ]

    for sid, (_fred, name, _unit, _source, rid, _yoy) in flow.SERIES.items():
        last = conn.execute(
            "SELECT max(known) AS d FROM observation WHERE series_id = %s AND known <= %s", (sid, today)
        ).fetchone()["d"]
        if last is None:
            lines.append(f"오래 안 바뀐 지표: {name} (값 없음)")
        elif (today - last).days > STALE_DAYS["monthly" if rid else "daily"]:
            lines.append(f"오래 안 바뀐 지표: {name} (마지막 {last:%m.%d})")
    return lines


def today(conn, now: datetime) -> dict | None:
    """/plans 맨 아래 줄: 그날 점검의 문제 줄들. 점검이 죽었으면 원문 대신 BROKEN.
    점검 줄이 없으면 CHECK_BY 전엔 None(아직 안 돌 때), 그 뒤엔 MISSING(멈춘 점검이 '문제 없음'처럼 보이지 않게)."""
    day = now.date()
    r = conn.execute("SELECT ok, note FROM job_run WHERE job = %s AND day = %s", (CHECK, day)).fetchone()
    if not r:
        return None if now.time() < CHECK_BY else {"day": day, "problems": [MISSING]}
    return {"day": day, "problems": (r["note"] or "").splitlines() if r["ok"] else [BROKEN]}

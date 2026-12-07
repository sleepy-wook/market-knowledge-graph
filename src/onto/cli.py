"""명령줄: onto add KLAC [--since 2026-09-01] · onto watch add|remove|list(관심 종목) · onto refresh(관심 종목 전부 받기) · onto flow-sync(지표 · 연준 성명 · 주장) · onto minutes-sync(연준 의사록의 주장) ·onto news-sync(바깥 사건) · onto story-sync(이야기 노드) · onto story-retag(이야기에 회사 다시 붙이기) · onto story-recheck(지난 14일 이야기 · 10-K 인용을 새 규칙으로 한 번 다시 보기) · onto ask(AI가 매일 묻고 답한 것) · onto sync-kis(선택 부품: KIS 자동 기록) · onto check(매일 점검)."""

import argparse
import os
from datetime import date, timedelta
from pathlib import Path

LLM_MODEL = "claude-haiku-5-5"
JUDGE_MODEL = "claude-sonnet-5-5"  # 판정만: 이야기의 예/아니오 · 지표 고르기(story.py 머리말), 10-K 인용 판정


def load_env(path: Path = Path(".env")) -> None:
    """KEY=VALUE 줄을 환경변수로(이미 있으면 그대로). 값은 출력하지 않는다."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


def claude_llm(model: str = LLM_MODEL):
    import anthropic

    client = anthropic.Anthropic()

    def llm(prompt: str) -> str:
        m = client.messages.create(model=model, max_tokens=4000, messages=[{"role": "user", "content": prompt}])
        return next(b.text for b in m.content if b.type == "text")

    llm.model = model  # relation.extracted_by에 남는다
    return llm


def claude_chat(model: str = JUDGE_MODEL):
    """도구를 쓰는 대화 한 번(ask.py의 chat). 블록은 dict로 바꿔 돌려준다."""
    import anthropic

    client = anthropic.Anthropic()

    def chat(system: str | None, messages: list, tools: list) -> dict:
        extra = ({"system": system} if system else {}) | ({"tools": tools} if tools else {})
        m = client.messages.create(model=model, max_tokens=2000, messages=messages, **extra)
        blocks = []
        for b in m.content:
            if b.type == "text":
                blocks.append({"type": "text", "text": b.text})
            elif b.type == "tool_use":
                blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
        return {"content": blocks, "usage": {"in": m.usage.input_tokens, "out": m.usage.output_tokens}}

    chat.model = model
    return chat


def main(argv: list[str] | None = None) -> None:
    """크론 작업(health.JOBS)과 onto check는 끝난 결과를 job_run에 남긴다(실패해도 남기고 오류는 그대로 올라간다)."""
    import sys

    from onto import health

    words = [a for a in (sys.argv[1:] if argv is None else argv) if not a.startswith("-")]
    job = words[0] if words else None
    if job not in health.JOBS and job != health.CHECK:
        _main(argv)
        return
    load_env()
    with health.recorded(os.environ.get("ONTO_DSN"), job, date.today()) as out:
        out["note"] = _main(argv)


def _main(argv: list[str] | None = None) -> str | None:
    """돌려주는 값: job_run에 남길 요약(onto check의 문제 줄들). 나머지 명령은 None."""
    from onto.db import apply_schema, connect
    from onto.ingest import add_company
    from onto.sec import SecClient

    ap = argparse.ArgumentParser(prog="onto")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="회사 하나를 넣는다")
    a.add_argument("ticker")
    a.add_argument("--since", type=date.fromisoformat, default=date.today() - timedelta(days=90))
    wa = sub.add_parser("watch", help="관심 종목: add TICKER [--note 메모] · remove TICKER · list")
    wa.add_argument("action", choices=("add", "remove", "list"))
    wa.add_argument("ticker", nargs="?")
    wa.add_argument("--note")
    sub.add_parser(
        "refresh", help="관심 종목 전부의 새 공시 · 임원 매매를 받는다(KIS 키가 있으면 보유 종목도 관심 종목에 넣는다)"
    )
    sub.add_parser("ask", help="AI가 오늘의 소재로 묻고 도구를 불러 답한 것을 공개 화면용으로 저장한다(하루 한 번)")
    k = sub.add_parser(
        "sync-kis",
        help="KIS 잔고 · 체결로 매매 계획의 샀다 · 팔았다를 적고 내 종목 한 장(%%)을 저장한다(KIS 키가 있을 때만)",
    )
    k.add_argument("--dry-run", action="store_true", help="무엇을 적을지만 보여 주고 DB는 그대로 둔다")
    f = sub.add_parser("flow-sync", help="원인 사슬: 지표 값 · 물가 발표 · 연준 성명을 받고 성명에서 주장을 뽑는다")
    f.add_argument("--since", type=date.fromisoformat, help="이 날부터(기본 2022-01-01)")
    f.add_argument("--no-llm", action="store_true", help="주장 뽑기는 건너뛴다(AI 키 없이)")
    f.add_argument("--reread", action="store_true", help="읽은 성명도 다시 읽어 주장을 갈아 끼운다(AI 비용이 든다)")
    m = sub.add_parser(
        "minutes-sync", help="연준 의사록: 성명을 넣어 둔 회의의 의사록에서 주장을 뽑는다(AI 비용, 한 건 한 번)"
    )
    m.add_argument("--since", type=date.fromisoformat, help="이 날 뒤 회의부터(기본 2022-01-01)")
    w = sub.add_parser("news-sync", help="바깥 사건: 위키백과 '오늘의 사건' 목록에서 고른 줄을 사건으로 넣는다")
    w.add_argument("--since", type=date.fromisoformat, help="이 날부터(기본 2026-01-01)")
    t = sub.add_parser(
        "story-sync",
        help="이야기 노드: 기사 제목(GDELT)에서 평소보다 튄 낱말을 찾아 이야기를 만들거나 잇는다. "
        "15분마다: 오늘(UTC) 지금까지의 제목으로 세고, UTC 자정 + 20분 뒤 첫 실행이 어제를 마감한다",
    )
    t.add_argument("--since", type=date.fromisoformat, help="이 날부터(기본 2026-09-01)")
    t.add_argument("--workers", type=int, default=6, help="나란히 받는 수(기본 6. 하루치가 분 단위 파일 1,440개다)")
    rt = sub.add_parser(
        "story-retag",
        help="이미 만든 이야기에 회사를 다시 붙인다: 줄이 붙은 날의 제목을 다시 읽는다(AI 없음, 크론 아님)",
    )
    rt.add_argument("--since", type=date.fromisoformat, required=True, help="이 날 뒤로 줄이 붙은 날만")
    rt.add_argument("--workers", type=int, default=6, help="나란히 받는 수(기본 6)")
    rc = sub.add_parser(
        "story-recheck",
        help="한 번 다시 보기: 지난 14일 이야기에 다시 안 튄 날의 줄 · 더 고른 제목 · 지표 판정을 채우고, 10-K 인용도 판정한다(AI 비용, 크론 아님)",
    )
    rc.add_argument("--workers", type=int, default=6, help="나란히 받는 수(기본 6)")
    sub.add_parser("check", help="매일 점검: 안 돈 · 실패한 크론, 빠진 물가 발표, 결정 아닌 FOMC, 오래된 지표(AI 없음)")
    args = ap.parse_args(argv)

    load_env()
    if args.cmd == "sync-kis":
        from onto.kis import KisClient, snapshot, sync

        if not os.environ.get("ONTO_DSN"):
            raise SystemExit("ONTO_DSN이 없다(.env)")
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            kis = KisClient.from_env()
            done = sync(conn, kis, date.today())
            mine = snapshot(conn, kis, date.today())
            if args.dry_run:
                conn.rollback()
        head = f"{date.today()} sync-kis" + ("(dry-run, 적지 않음)" if args.dry_run else "")
        print(f"{head}: " + ("; ".join(done) if done else "바뀐 것 없음"))
        weights = ", ".join(f"{h['ticker']} {h['weight']}%" for h in mine["holdings"]) or "보유 종목 없음"
        cash = f"{mine['cash_pct']}%" if mine["cash_pct"] is not None else "못 읽음"
        print(f"내 종목 한 장: {weights}; 달러 현금 {cash}; 같이 움직이는 짝 {len(mine['pairs'])}")
        return
    if args.cmd == "flow-sync":
        from onto import flow

        need = ("ONTO_DSN",) if args.no_llm else ("ONTO_DSN", "ANTHROPIC_API_KEY")
        if missing := [k for k in need if not os.environ.get(k)]:
            raise SystemExit(f"{', '.join(missing)}가 없다(.env). 값은 출력하지 않는다")
        # FRED는 모르는 이름표를 끊는다(2026-12 확인) → 이름을 지어 붙이지 않고 requests 기본 이름표로, 천천히
        fetch = SecClient(None, per_second=2.0)
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            stats = flow.sync(
                conn,
                fetch,
                None if args.no_llm else claude_llm(),
                date.today(),
                since=args.since or flow.START,
                reread=args.reread,
            )
        print(f"{date.today()} flow-sync: {stats}")
        return
    if args.cmd == "minutes-sync":
        from onto import flow

        if missing := [k for k in ("ONTO_DSN", "ANTHROPIC_API_KEY") if not os.environ.get(k)]:
            raise SystemExit(f"{', '.join(missing)}가 없다(.env). 값은 출력하지 않는다")
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            stats = flow.read_minutes(
                conn, SecClient(None, per_second=2.0), claude_llm(), date.today(), since=args.since or flow.START
            )
        print(f"{date.today()} minutes-sync: {stats}")
        return
    if args.cmd == "news-sync":
        from onto import news

        if missing := [k for k in ("ONTO_DSN", "ANTHROPIC_API_KEY") if not os.environ.get(k)]:
            raise SystemExit(f"{', '.join(missing)}가 없다(.env). 값은 출력하지 않는다")
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            stats = news.sync(
                conn,
                SecClient(news.USER_AGENT, per_second=1 / 6),
                claude_llm(),
                date.today(),
                since=args.since or news.START,
            )
        print(f"{date.today()} news-sync: {stats}")
        return
    if args.cmd == "story-retag":
        import json

        from onto import story
        from onto.sec import TICKERS_URL

        if missing := [k for k in ("ONTO_DSN", "SEC_USER_AGENT") if not os.environ.get(k)]:
            raise SystemExit(f"{', '.join(missing)}가 없다(.env). 값은 출력하지 않는다")
        names = story.company_names(json.loads(SecClient(os.environ["SEC_USER_AGENT"])(TICKERS_URL)))
        with connect(os.environ["ONTO_DSN"]) as conn:
            added = story.retag(conn, story.Gal(args.workers), names, args.since)
        print(f"{date.today()} story-retag: 새로 붙인 회사 {added}")
        return
    if args.cmd == "story-recheck":
        import json

        from onto import ingest, story
        from onto.sec import TICKERS_URL

        if missing := [k for k in ("ONTO_DSN", "ANTHROPIC_API_KEY") if not os.environ.get(k)]:
            raise SystemExit(f"{', '.join(missing)}가 없다(.env). 값은 출력하지 않는다")
        ua = os.environ.get("SEC_USER_AGENT")
        names = story.company_names(json.loads(SecClient(ua)(TICKERS_URL))) if ua else None
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            judged = ingest.judge_exposures(conn, claude_llm(JUDGE_MODEL))
            stats = story.recheck(
                conn, story.Gal(args.workers), claude_llm(), claude_llm(JUDGE_MODEL), date.today(), names=names
            )
        print(f"{date.today()} story-recheck: {stats}, 10-K 인용 판정 {judged}")
        return
    if args.cmd == "story-sync":
        import json
        from datetime import UTC, datetime
        from functools import cache

        from onto import story
        from onto.sec import TICKERS_URL

        if missing := [k for k in ("ONTO_DSN", "ANTHROPIC_API_KEY") if not os.environ.get(k)]:
            raise SystemExit(f"{', '.join(missing)}가 없다(.env). 값은 출력하지 않는다")
        # 회사 꼬리표는 SEC 회사 목록이 있을 때만 붙인다(SEC_USER_AGENT가 없으면 이야기만 만든다).
        # 15분마다 돌고 대부분의 실행은 줄을 쓰지 않으니 목록은 줄을 쓸 때 처음 받는다
        ua = os.environ.get("SEC_USER_AGENT")
        names = cache(lambda: story.company_names(json.loads(SecClient(ua)(TICKERS_URL)))) if ua else None
        now = datetime.now(UTC).replace(tzinfo=None)
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            stats = story.sync_now(
                conn,
                story.Gal(args.workers),
                claude_llm(),
                now,
                since=args.since or story.START,
                names=names,
                judge=claude_llm(JUDGE_MODEL),
            )
        print(f"{now:%Y-%m-%d %H:%M} UTC story-sync: {stats}")
        return
    if args.cmd == "ask":
        from onto import ask

        if missing := [k for k in ("ONTO_DSN", "ANTHROPIC_API_KEY") if not os.environ.get(k)]:
            raise SystemExit(f"{', '.join(missing)}가 없다(.env). 값은 출력하지 않는다")
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            stats = ask.sync(conn, claude_chat(), date.today())
        print(f"{date.today()} ask: {stats}")
        return
    if args.cmd == "check":
        from onto import health

        if not os.environ.get("ONTO_DSN"):
            raise SystemExit("ONTO_DSN이 없다(.env)")
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            problems = health.check(conn, date.today())
        print(f"{date.today()} check: " + ("; ".join(problems) if problems else "문제 없음"))
        return "\n".join(problems) or None
    if args.cmd == "watch":
        from onto import ingest, queries

        if args.action != "list" and not args.ticker:
            raise SystemExit("티커가 필요하다: onto watch add KLAC")
        need = ("ONTO_DSN", "SEC_USER_AGENT") if args.action == "add" else ("ONTO_DSN",)
        if missing := [k for k in need if not os.environ.get(k)]:
            raise SystemExit(f"{', '.join(missing)}가 없다(.env). 값은 출력하지 않는다")
        try:
            with connect(os.environ["ONTO_DSN"]) as conn:
                apply_schema(conn)
                if args.action == "add":
                    fetch = SecClient(os.environ["SEC_USER_AGENT"])
                    print(args.ticker.upper(), ingest.watch_add(conn, args.ticker, fetch, date.today(), args.note))
                elif args.action == "remove":
                    print(args.ticker.upper(), "뺌" if ingest.watch_remove(conn, args.ticker) else "관심 종목이 아님")
                for r in queries.watchlist(conn):
                    print(
                        f"  {r['ticker']:<6} {r['added']}  마지막 공시 {r['last_filed'] or '없음'}  {r['note'] or ''}"
                    )
        except ValueError as e:
            raise SystemExit(str(e)) from None
        return
    for k in ("SEC_USER_AGENT", "ANTHROPIC_API_KEY", "ONTO_DSN"):
        if not os.environ.get(k):
            raise SystemExit(f"{k}가 없다(.env). 값은 출력하지 않는다")
    if args.cmd == "refresh":
        from onto import ingest

        held, kis_note = [], None
        if os.environ.get("ONTO_KIS_ENV") or os.environ.get("KIS_APP_KEY"):
            from onto.kis import KisClient

            try:
                held = list(KisClient.from_env().holdings())
            except Exception as e:  # noqa: BLE001 KIS가 안 돼도 공시는 받는다
                kis_note = f"KIS 잔고를 못 읽음({type(e).__name__}) → 보유 종목 편입은 건너뜀"
        with connect(os.environ["ONTO_DSN"]) as conn:
            apply_schema(conn)
            stats = ingest.refresh(conn, SecClient(os.environ["SEC_USER_AGENT"]), claude_llm(), date.today(), held)
            stats["judged"] = ingest.judge_exposures(conn, claude_llm(JUDGE_MODEL))  # 새로 뽑은 10-K 인용(판정 전)만
        if kis_note:
            stats["notes"].append(kis_note)
        print(f"{date.today()} refresh: {stats}")
        if stats["failed"]:
            raise SystemExit(1)
        return
    with connect(os.environ["ONTO_DSN"]) as conn:
        apply_schema(conn)
        stats = add_company(
            conn, args.ticker.upper(), SecClient(os.environ["SEC_USER_AGENT"]), claude_llm(), args.since
        )
    print(stats)


if __name__ == "__main__":
    main()

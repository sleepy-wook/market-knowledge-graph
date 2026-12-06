"""MCP 서버: 폰 Claude 앱이 부르는 도구(회사 읽기 4개 + 관심 종목 2개 + 매매 계획 3개 + 내 종목 점검 1개 + 원인 사슬 3개)와 로그인 없는 공개 화면(/ · /plans · /market).

  claude.ai ──https──▶ (Cloudflare 터널) ──▶ 127.0.0.1:8101 (이 프로세스) ──▶ Postgres

인증: GitHub OAuth(FastMCP GitHubProvider) + ONTO_ALLOWED_GITHUB_LOGIN 계정만 허용.
GitHub 로그인만으로는 아무 GitHub 사용자나 통과하므로 계정 검사가 반드시 붙어 있어야 한다.
공개 화면은 매매 계획을 읽기만 한다(쓰기는 로그인한 도구로만).
인증 값이 없으면 켜지지 않는다. --no-auth는 서버 안에서 시험할 때만(127.0.0.1에만 열림).
--web-only는 공개 화면만 켠다(도구 없음, 인증 값 필요 없음): 도구를 다른 MCP 서버에 끼워 쓸 때.
"""

import argparse
import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastmcp import FastMCP

from onto import ask, flow, graph, plans, queries
from onto.db import connect

HOST = "127.0.0.1"  # 터널(cloudflared)만 붙는다. LAN · Tailscale로 직접 열지 않음
PORT = 8101
REDIRECT_URIS = ["https://claude.ai/api/mcp/auth_callback", "http://localhost:*", "http://127.0.0.1:*"]
NOT_IN_GRAPH = "이 회사는 아직 그래프에 없다. 서버에서 `onto add <TICKER>`로 넣어야 한다."

INSTRUCTIONS = """미국 상장사 지식 그래프(SEC 공시 원문 기반). 모든 사실에 출처 url이 붙어 있다.
답할 때 출처 url을 함께 보여 줄 것. 숫자는 문자열로 온다(정확한 10진수). 최신 뉴스는 이 도구가 아니라 웹 검색으로.
매매 계획(set_plan · record_trade · my_plans)은 사용자가 정한 진입 · 손절 · 익절가를 받아 적는 장부다.
가격을 대신 정하거나 사라 · 팔아라고 권하지 말 것. 계획을 물으면 기억이 아니라 my_plans로 읽을 것.
"내 종목 어때?" · "점검해 줘"에는 check_holdings로 사실을 모아, 사용자가 적은 이유와 가격선에 맞대어 보여 줄 것(판단은 사용자).
원인 사슬(flow · add_event · add_claim)은 지표 · 사건과 "출처가 말한 A → B"만 담는다. 선은 출처가 그렇게 말했을 때만 잇고,
새 개념("금리 인상 기조" 같은 것)을 점으로 만들지 말 것. 기사 본문이나 긴 인용은 넣지 않는다(제목 + 링크)."""
WEB = Path(__file__).parent / "web"
PAGES = {"/": "index.html", "/plans": "plans.html", "/market": "market.html", "/site.css": "site.css"}


def _plain(v):
    """JSON으로 보낼 수 있게: 날짜는 'YYYY-MM-DD', Decimal은 문자열(정확한 값 그대로)."""
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def _day(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


def _since(s: str | None, days: int) -> date:
    return date.fromisoformat(s) if s else date.today() - timedelta(days=days)


def build_server(dsn: str, fetch=None, web: bool = True, holdings=None, **kwargs) -> FastMCP:
    """fetch(url) -> bytes: 그래프에 없는 회사에 계획을 정할 때 SEC 티커 목록을 받는 데 쓴다(없으면 그 경우 거절).
    web=False: 도구만(공개 화면 길 없음). 다른 서버에 끼워 쓸 때 그 서버 주소로 화면이 따라 나가지 않게.
    holdings() -> {티커: {"avg", "now", ...}}: 잔고(선택 부품 KIS). 없거나 실패하면 점검은 계획 종목만 본다."""
    mcp = FastMCP("wook-ontology", instructions=INSTRUCTIONS, **kwargs)

    def lookup(conn, company: str):
        c = queries.find_company(conn, company)
        return (c, None) if c else (None, NOT_IN_GRAPH)

    @mcp.tool
    def find_company(query: str) -> dict:
        """회사 찾기. 티커(KLAC) · 현재 이름(KLA Corp) · 옛 이름(KLA-Tencor) 어느 것이든. 없으면 company가 null."""
        with connect(dsn) as conn:
            c, note = lookup(conn, query)
        return _plain({"company": c, "note": note})

    @mcp.tool
    def recent_filings(company: str, since: str | None = None, forms: list[str] | None = None) -> dict:
        """최근 SEC 공시(최신 먼저). since: 'YYYY-MM-DD'(기본 90일 전). forms 기본 ['8-K'](예: ['10-K','10-Q','8-K']).
        8-K의 items: 2.02 실적, 5.02 임원 교체, 8.01 기타, 1.01 중요 계약 등."""
        with connect(dsn) as conn:
            c, note = lookup(conn, company)
            rows = (
                queries.recent_filings(conn, c["ticker"], _since(since, 90), tuple(forms or ["8-K"]))
                if c and c["ticker"]
                else []
            )
        return _plain({"company": c, "filings": rows, "note": note})

    @mcp.tool
    def insider_trades(company: str, since: str | None = None) -> dict:
        """임원 · 이사 매매(Form 4, 최신 먼저). since 기본 90일 전.
        code: P 장내 매수, S 장내 매도, A 보상 지급, M 옵션 행사, F 세금 원천징수, G 증여.
        plan_10b5_1: 미리 정한 매매 계획에 따른 거래면 true, 옛 양식이라 표시가 없으면 null."""
        with connect(dsn) as conn:
            c, note = lookup(conn, company)
            rows = queries.insider_trades(conn, c["ticker"], _since(since, 90)) if c and c["ticker"] else []
        return _plain({"company": c, "trades": rows, "note": note})

    @mcp.tool
    def company_relations(company: str) -> dict:
        """회사에서 나가는 관계(예: has_customer 큰 고객). 10-K 원문 인용(quote)과 출처(source_url)가 붙어 있다.
        object_name이 null이면 공시가 고객 이름을 밝히지 않은 것(이름을 추측하지 말 것)."""
        with connect(dsn) as conn:
            c, note = lookup(conn, company)
            rows = queries.relations(conn, c["ticker"]) if c and c["ticker"] else []
        return _plain({"company": c, "relations": rows, "note": note})

    @mcp.tool
    def watchlist() -> dict:
        """관심 종목(매일 아침 공시를 받는 회사들). added 넣은 날, note 메모, last_filed 받아 둔 마지막 공시 날짜.
        넣고 빼기는 서버에서 `onto watch add/remove <TICKER>`로 한다(이 도구는 읽기만)."""
        with connect(dsn) as conn:
            return _plain({"watch": queries.watchlist(conn)})

    @mcp.tool
    def whats_new(since: str | None = None) -> dict:
        """관심 종목에 since('YYYY-MM-DD', 기본 3일 전) 이후 제출된 공시(filings)와 임원 매매(trades, Form 4), 최신 먼저.
        "간밤에 뭐 들어왔어?"에는 이 도구를 쓸 것. 8-K의 items와 거래 code의 뜻은 recent_filings · insider_trades 설명과 같다."""
        with connect(dsn) as conn:
            return _plain(queries.whats_new(conn, _since(since, 3)))

    def write(company: str, work) -> dict:
        """회사를 찾아(없으면 회사 줄만 만들어) work(conn, cik)를 한 묶음으로 실행. 거절은 ok=False와 이유로."""
        try:
            with connect(dsn) as conn:
                c = queries.find_company(conn, company) or plans.ensure_company(conn, company.strip(), fetch)
                return _plain({"ok": True, "company": c, **work(conn, c["cik"])})
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @mcp.tool
    def set_plan(
        company: str,
        entry: float | None = None,
        stop: float | None = None,
        target: float | None = None,
        reason: str | None = None,
        on: str | None = None,
    ) -> dict:
        """매매 계획을 정하거나 고친다. entry 진입가 · stop 손절가 · target 익절가(달러). 사용자가 말한 값만 적을 것.
        살아 있는 계획이 없으면 새로 정하고(세 가격 모두 필요), 있으면 준 칸만 고친다(옛 값은 기록에 남는다).
        reason: 왜 정했는지 · 왜 고쳤는지. on: 'YYYY-MM-DD'(기본 오늘). result: set 새로 정함 | change 고침 | same 그대로.
        reason은 공개 웹에 그대로 실린다: 수량 · 금액 · 계좌 정보를 적지 말 것."""
        return write(
            company,
            lambda conn, cik: {
                "result": plans.set_plan(conn, cik, entry=entry, stop=stop, target=target, reason=reason, on=_day(on))
            },
        )

    @mcp.tool
    def record_trade(
        company: str,
        side: str,
        price: float,
        qty: float | None = None,
        on: str | None = None,
        note: str | None = None,
    ) -> dict:
        """실제로 샀다 · 팔았다를 체결마다 한 줄씩 적는다. side: 'buy' | 'sell'. price: 체결가(달러). on: 'YYYY-MM-DD'(기본 오늘).
        나눠 사고 나눠 팔 수 있다. qty(수량, 주)를 주면 평균가와 비중이 계산되고, 일부만 팔면 보유로 남는다.
        qty 없이 sell을 적으면 '다 팔았다'로 보고 계획이 끝난다.
        qty는 비공개다(공개 웹에는 비중 %로만 나간다). note는 공개 웹에 그대로 실린다: 수량 · 금액 · 계좌 정보를 적지 말 것."""
        return write(
            company,
            lambda conn, cik: {"status": plans.record_trade(conn, cik, side, price, qty=qty, on=_day(on), note=note)},
        )

    @mcp.tool
    def my_plans(status: str = "open") -> dict:
        """내 매매 계획과 기록. status: 'open'(기다림 waiting + 보유 holding, 기본) | 'closed'(끝남) | 'all'.
        events: set 정함 · change 고침(changes에 {칸: [옛 값, 새 값]}) · buy · sell(price 체결가, qty 수량, weight 비중 %).
        bought · sold: 평균 산 · 판 가격. shares: 남은 수량, remaining_pct: 남은 비중 %.
        끝난 계획: return_pct 수익률 %, exit: target 익절가 이상 | stop 손절가 이하 | manual 그 사이.
        qty · shares는 이 도구(로그인)에서만 보이고 공개 웹에는 나가지 않는다."""
        try:
            with connect(dsn) as conn:
                return _plain({"plans": plans.list_plans(conn, status, private=True)})
        except ValueError as e:
            return {"plans": [], "error": str(e)}

    @mcp.tool
    def check_holdings(since_days: int = 30) -> dict:
        """내 종목 점검: 살아 있는 계획 종목 + 증권사 잔고 종목마다, 기준일 뒤에 생긴 사실과 가격 위치를 모아 준다.
        기준일: 계획이 있으면 계획을 정한 날, 없으면 since_days일 전(기본 30, 1~365로 맞춘다).
        종목마다 plan(진입 · 손절 · 익절 · reason 산 이유), price(now 현재가 · avg 평균 매입가 · vs_avg_pct · to_stop_pct · to_target_pct),
        filings(공시) · stories(제목에 이 회사 이름이 나온 기사 묶음) · fed(그 사이 연준 결정) ·
        exposures(회사가 최근 10-K에서 영향받는다고 쓴 지표: quote 인용문, then 기준일 값, now 지금 값, change 변화) · last_earnings(마지막 실적 발표).
        이렇게 답할 것:
        1) reason이 있으면 확인할 수 있는 조건 몇 개로 나눠, 조건마다 위 사실 중 맞는 것 · 어긋나는 것을 출처 url과 함께 적고
           "그대로" · "흔들림" · "확인할 자료 없음" 가운데 하나로 표시한다. reason이 없으면 이유 점검은 건너뛰었다고 말하고,
           산 이유와 손절 · 익절을 적어 두면(set_plan) 다음부터 맞대어 볼 수 있다고 알린다
        2) 가격: 손절가 · 익절가까지 몇 %, 평균 매입가보다 몇 %
        3) 회사가 영향받는다고 쓴 지표가 기준일 뒤 움직였으면 인용문과 함께. 그 움직임이 회사에 좋은지 나쁜지는 인용문이 말할 때만
        4) 다음에 볼 것(실적 발표 · 공시처럼 날짜가 있는 사실만). 다음 실적 발표 날짜 · 애널리스트 목표가는 이 도구에 없다(가격 쪽 도구가 있으면 그쪽에서)
        사라 · 팔아라 · 들고 있어라 · 전망은 말하지 말 것. 판단은 사용자가 한다. 수량 · 금액은 이 도구가 내보내지 않는다."""
        held, note = {}, None
        if holdings is not None:
            try:
                held = holdings() or {}
            except (Exception, SystemExit) as e:  # noqa: BLE001 잔고를 못 읽어도 계획 종목은 본다
                note = f"증권사 잔고를 못 읽음({type(e).__name__}). 계획 종목만 봤다"
        num = lambda v: Decimal(str(v)) if v not in (None, "") else None  # 숫자는 문자열로 나가게
        held = {t: {k: num(v.get(k)) for k in ("avg", "now")} for t, v in held.items()}  # 수량은 넘기지 않는다
        with connect(dsn) as conn:
            items = queries.check(conn, date.today(), held, max(1, min(since_days, 365)))
        missing = [i["ticker"] for i in items if not i["in_graph"]]
        if missing:
            note = (
                note + ". " if note else ""
            ) + f"그래프에 없어 사실을 못 모은 종목: {', '.join(missing)} (서버에서 `onto watch add <TICKER>`)"
        return _plain({"items": items, "note": note})

    @mcp.tool
    def flow_asof(asof: str | None = None, since: str | None = None) -> dict:
        """원인 사슬: asof('YYYY-MM-DD', 기본 오늘)까지 알려진 지표 값 · 사건 · 주장. since 기본 180일 전.
        지표 점은 [알려진 날, 값](월간 물가는 발표일에 나타난다). 주장의 from · to는 'series:brent' · 'event:fomc-2026-06-17' 꼴.
        verified가 false면 손으로 넣은 주장(원문 대조 안 함). 과거 시점을 물으면 asof를 그날로 줄 것."""
        with connect(dsn) as conn:
            return _plain(flow.read(conn, _day(asof), _since(since, 180)))

    def flow_write(work) -> dict:
        try:
            with connect(dsn) as conn:
                return {"ok": True, **work(conn)}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    @mcp.tool
    def add_event(title: str, happened: str, url: str, source: str, known: str | None = None) -> dict:
        """원인 사슬에 사건 하나를 넣는다(공개 화면에 실린다). title: 사실 한 줄. happened: 일어난 날 'YYYY-MM-DD'.
        url · source: 그 사실을 실은 곳의 링크와 이름(예: NPR). known: 알려진 날(기본 happened).
        돌려주는 key(예: news-2026-03-01-1)를 add_claim에서 쓴다. 의견이나 전망은 사건이 아니다."""
        return flow_write(lambda conn: {"key": flow.add_event(conn, title, _day(happened), url, source, _day(known))})

    @mcp.tool
    def add_claim(
        from_: str, to: str, url: str, source: str, stated: str, strength: int = 2, quote: str | None = None
    ) -> dict:
        """출처가 "from → to"라고 말한 것을 선으로 잇는다(공개 화면에 실린다). 양 끝은 이미 있는 점만:
        지표 brent(유가) · cpi_energy(에너지 물가) · cpi(소비자물가) · policy(기준금리) · y2(2년물) 또는 사건 key.
        strength: 3 직접 원인이라고 말함 · 2 여러 원인 중 하나 · 1 언급만. stated: 출처가 그렇게 말한 날. url · source: 그 출처.
        출처가 직접 말한 연결만 넣을 것(추론 금지). quote는 정부 · 연준 같은 공공 문서의 짧은 문장만, 기사는 비울 것.
        added가 false면 같은 출처의 같은 주장이 이미 있다."""
        return flow_write(
            lambda conn: {"added": flow.add_claim(conn, from_, to, url, source, _day(stated), strength, quote)}
        )

    if not web:
        return mcp

    for path, handler in _web_handlers(dsn):
        mcp.custom_route(path, methods=["GET"])(handler)
    return mcp


def _web_handlers(dsn: str) -> list:
    """공개 화면(로그인 없음): 읽기만. / 지도(질문 포함) · /plans 매매 기록 · /market 시장, 자료는 /api/graph · /api/ask · /api/plans.
    /api/graph는 그날의 점 · 출처 달린 선 · 점수(?asof=YYYY-MM-DD, 기본 오늘),
    /api/plans의 수량은 비중(%)으로만 나간다(list_plans의 private=False). "mine"은 내 종목 한 장(queries.mine, %와 출처만).
    "health"는 오늘 점검(health.today: 문제 줄만, 작업의 오류 원문은 나가지 않는다. 07:50 넘어 점검이 없으면 그 한 줄)."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse, Response

    def page(name: str):
        kind = "text/css" if name.endswith(".css") else "text/html"

        async def serve(request):
            body = (WEB / name).read_text(encoding="utf-8")
            return Response(body, media_type=f"{kind}; charset=utf-8", headers={"Cache-Control": "no-cache"})

        return serve

    def api(read):
        async def serve(request):
            def run():
                with connect(dsn) as conn:
                    return _plain(read(conn, request))

            try:
                return JSONResponse(await run_in_threadpool(run), headers={"Cache-Control": "no-cache"})
            except ValueError:
                return JSONResponse({"error": "날짜는 YYYY-MM-DD"}, status_code=400)

        return serve

    def plans_page(conn, request):
        from onto import health

        now = datetime.now()
        return {
            "plans": plans.list_plans(conn, "all"),
            "mine": queries.mine(conn, now.date()),
            "health": health.today(conn, now),  # 오늘 점검의 문제 줄(코드가 만든 말만), 07:50 넘어 점검이 없으면 그것도
        }

    return [
        *((path, page(name)) for path, name in PAGES.items()),
        ("/api/plans", api(plans_page)),
        ("/api/ask", api(lambda conn, request: ask.read(conn, _day(request.query_params.get("day"))))),
        ("/api/graph", api(lambda conn, request: graph.read(conn, _day(request.query_params.get("asof"))))),
    ]


def web_app(dsn: str):
    """공개 화면만 있는 앱(도구 · /mcp 없음). 도구를 다른 서버(허브)에 끼워 쓰고 이 주소는 화면만 맡을 때."""
    from starlette.applications import Starlette
    from starlette.routing import Route

    return Starlette(routes=[Route(path, handler, methods=["GET"]) for path, handler in _web_handlers(dsn)])


def _github_auth():
    from fastmcp.exceptions import AuthorizationError
    from fastmcp.server.auth.providers.github import GitHubProvider
    from fastmcp.server.middleware import AuthMiddleware

    need = ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET", "ONTO_MCP_BASE_URL", "ONTO_ALLOWED_GITHUB_LOGIN")
    missing = [k for k in need if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"인증 값이 없다(.env): {', '.join(missing)}. 값은 출력하지 않는다")
    login = os.environ["ONTO_ALLOWED_GITHUB_LOGIN"]

    def only_me(ctx) -> bool:
        if (ctx.token.claims.get("login") if ctx.token else None) != login:
            raise AuthorizationError("허용되지 않은 계정")
        return True

    auth = GitHubProvider(
        client_id=os.environ["GITHUB_CLIENT_ID"],
        client_secret=os.environ["GITHUB_CLIENT_SECRET"],
        base_url=os.environ["ONTO_MCP_BASE_URL"],
        required_scopes=["read:user"],  # 기본값 "user"는 프로필 쓰기 권한까지 포함
        allowed_client_redirect_uris=REDIRECT_URIS,
    )
    return {"auth": auth, "middleware": [AuthMiddleware(auth=only_me)]}


def main(argv: list[str] | None = None) -> None:
    from onto.cli import load_env

    ap = argparse.ArgumentParser(prog="onto-mcp")
    ap.add_argument("--no-auth", action="store_true", help="서버 안 시험용(127.0.0.1). 터널에 붙이지 말 것")
    ap.add_argument("--web-only", action="store_true", help="공개 화면만(도구 · /mcp 없음)")
    args = ap.parse_args(argv)
    load_env()
    if not os.environ.get("ONTO_DSN"):
        raise SystemExit("ONTO_DSN이 없다(.env)")
    from onto.db import apply_schema
    from onto.sec import SecClient

    with connect(os.environ["ONTO_DSN"]) as conn:  # 새 표가 생긴 판으로 올려도 켜질 때 맞춰진다
        apply_schema(conn)
    if args.web_only:
        import uvicorn

        uvicorn.run(web_app(os.environ["ONTO_DSN"]), host=HOST, port=PORT)
        return
    fetch = SecClient(os.environ["SEC_USER_AGENT"]) if os.environ.get("SEC_USER_AGENT") else None
    from onto.kis import holdings_source

    # 선택 부품: 잔고(현재가 · 평균 매입가). 허브는 onto의 .env를 dict로 읽어 같은 함수를 부른다
    holdings = holdings_source(os.environ)
    server = build_server(
        os.environ["ONTO_DSN"], fetch=fetch, holdings=holdings, **({} if args.no_auth else _github_auth())
    )
    server.run(transport="http", host=HOST, port=PORT)


if __name__ == "__main__":
    main()

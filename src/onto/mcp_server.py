"""MCP 서버: 폰 Claude 앱이 부르는 도구 4개.

  claude.ai ──https──▶ (Cloudflare 터널) ──▶ 127.0.0.1:8101 (이 프로세스) ──▶ Postgres

인증: GitHub OAuth(FastMCP GitHubProvider) + ONTO_ALLOWED_GITHUB_LOGIN 계정만 허용.
GitHub 로그인만으로는 아무 GitHub 사용자나 통과하므로 계정 검사가 반드시 붙어 있어야 한다.
인증 값이 없으면 켜지지 않는다. --no-auth는 서버 안에서 시험할 때만(127.0.0.1에만 열림).
"""

import argparse
import os
from datetime import date, timedelta
from decimal import Decimal

from fastmcp import FastMCP

from onto import queries
from onto.db import connect

HOST = "127.0.0.1"  # 터널(cloudflared)만 붙는다. LAN · Tailscale로 직접 열지 않음
PORT = 8101
REDIRECT_URIS = ["https://claude.ai/api/mcp/auth_callback", "http://localhost:*", "http://127.0.0.1:*"]
NOT_IN_GRAPH = "이 회사는 아직 그래프에 없다. 서버에서 `onto add <TICKER>`로 넣어야 한다."

INSTRUCTIONS = """미국 상장사 지식 그래프(SEC 공시 원문 기반). 모든 사실에 출처 url이 붙어 있다.
답할 때 출처 url을 함께 보여 줄 것. 숫자는 문자열로 온다(정확한 10진수). 최신 뉴스는 이 도구가 아니라 웹 검색으로."""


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


def _since(s: str | None, days: int) -> date:
    return date.fromisoformat(s) if s else date.today() - timedelta(days=days)


def build_server(dsn: str, **kwargs) -> FastMCP:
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

    return mcp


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
    args = ap.parse_args(argv)
    load_env()
    if not os.environ.get("ONTO_DSN"):
        raise SystemExit("ONTO_DSN이 없다(.env)")
    server = build_server(os.environ["ONTO_DSN"], **({} if args.no_auth else _github_auth()))
    server.run(transport="http", host=HOST, port=PORT)


if __name__ == "__main__":
    main()

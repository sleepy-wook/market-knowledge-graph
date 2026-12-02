"""MCP 도구가 부를 읽기 함수. SQL은 사용자가 쓴다. (과제 5)
모두 dict 목록(또는 dict)을 돌려준다."""

from datetime import date


def find_company(conn, query: str) -> dict | None:
    """티커 · 현재 이름 · 옛 이름 어느 것으로 찾아도(대소문자 무시) {"cik", "ticker", "name"}."""
    raise NotImplementedError("과제 5")


def recent_filings(conn, ticker: str, since: date, forms: tuple[str, ...] = ("8-K",)) -> list[dict]:
    """since 이후 공시, 최신 먼저. 행: {"filed", "form", "items", "url"}"""
    raise NotImplementedError("과제 5")


def insider_trades(conn, ticker: str, since: date) -> list[dict]:
    """since 이후 거래, 최신 먼저. 행: {"date", "owner", "title", "code", "shares", "price", "plan_10b5_1", "url"}"""
    raise NotImplementedError("과제 5")


def relations(conn, ticker: str) -> list[dict]:
    """이 회사에서 나가는 관계. 행: {"relation", "object_name", "object_cik", "fiscal_year", "share", "quote", "source_url"}"""
    raise NotImplementedError("과제 5")

"""회사 하나를 그래프에 넣기. (과제 3 + 4: 사용자)"""

from datetime import date


def add_company(conn, ticker: str, fetch, llm, since: date) -> dict:
    """ticker의 회사 · 공시 · 임원 매매(since 이후 Form 4) · 최신 10-K의 큰 고객 관계를 넣는다.

    - fetch(url) -> bytes, llm(prompt) -> str (테스트는 가짜를 넘긴다)
    - 큰 고객은 회사 노드로 만들되 그 회사의 공시는 받지 않는다(물어본 회사만 받는 원칙)
      SEC 티커 목록에 있는 회사면 cik를 이어 붙인다(이름이 달라도: 'Company Limited' vs 'CO LTD')
    - 두 번 돌려도 줄이 늘지 않는다
    돌려주는 값: {"inserted": {"filings": n, "insider_trades": n, "relations": n, ...}, "rejected": n}
    """
    raise NotImplementedError("과제 3 · 4")

"""MCP 도구가 부를 읽기 함수. 모두 dict 목록(또는 dict)을 돌려준다."""

import re
from datetime import date

from onto.sec import archive_url

# 이름 비교용: 대문자로, 글자 · 숫자가 아닌 것은 공백 하나로 ('KLA-Tencor' -> 'KLA TENCOR')
_NORM_SQL = "trim(regexp_replace(upper({col}), '[^A-Z0-9]+', ' ', 'g'))"


def find_company(conn, query: str) -> dict | None:
    """티커 · 현재 이름 · 옛 이름 어느 것으로 찾아도(대소문자 무시) {"cik", "ticker", "name"}.
    이름은 앞부분만 맞아도 된다('KLA-Tencor' -> 옛 이름 'KLA TENCOR CORP'). 티커가 정확히 맞으면 그쪽이 먼저."""
    q = re.sub(r"[^A-Z0-9]+", " ", query.upper()).strip()
    if not q:
        return None
    name, former = _NORM_SQL.format(col="c.name"), _NORM_SQL.format(col="f.name")
    return conn.execute(
        f"""
        SELECT c.cik, c.ticker, c.name
        FROM company c
        LEFT JOIN company_former_name f ON f.cik = c.cik
        WHERE upper(c.ticker) = upper(%(raw)s)
           OR {name} = %(q)s OR {name} LIKE %(q)s || ' %%'
           OR {former} = %(q)s OR {former} LIKE %(q)s || ' %%'
        ORDER BY (upper(c.ticker) = upper(%(raw)s)) IS TRUE DESC, c.cik
        LIMIT 1
        """,
        {"raw": query.strip(), "q": q},
    ).fetchone()


def recent_filings(conn, ticker: str, since: date, forms: tuple[str, ...] = ("8-K",)) -> list[dict]:
    """since 이후 공시, 최신 먼저. 행: {"filed", "form", "items", "url"}"""
    rows = conn.execute(
        """
        SELECT c.cik, f.accession, f.document, f.filed, f.form, f.items
        FROM company c
        JOIN filing_company fc ON fc.cik = c.cik
        JOIN filing f ON f.accession = fc.accession
        WHERE upper(c.ticker) = upper(%s) AND f.filed >= %s AND f.form = ANY(%s)
        ORDER BY f.filed DESC, f.accession DESC
        """,
        (ticker, since, list(forms)),
    ).fetchall()
    return [
        {
            "filed": r["filed"],
            "form": r["form"],
            "items": r["items"],
            "url": archive_url(r["cik"], r["accession"], r["document"]),
        }
        for r in rows
    ]


def insider_trades(conn, ticker: str, since: date) -> list[dict]:
    """since 이후 거래, 최신 먼저. 행: {"traded", "owner_name", "owner_cik", "title", "code", "shares", "price", "plan_10b5_1", "url"}"""
    rows = conn.execute(
        """
        SELECT c.cik, f.document, t.*
        FROM company c
        JOIN filing_company fc ON fc.cik = c.cik
        JOIN filing f ON f.accession = fc.accession
        JOIN insider_trade t ON t.accession = f.accession
        WHERE upper(c.ticker) = upper(%s) AND t.traded >= %s
        ORDER BY t.traded DESC, t.accession DESC, t.seq
        """,
        (ticker, since),
    ).fetchall()
    keys = ("traded", "owner_name", "owner_cik", "title", "code", "shares", "price", "plan_10b5_1")
    return [{**{k: r[k] for k in keys}, "url": archive_url(r["cik"], r["accession"], r["document"])} for r in rows]


def relations(conn, ticker: str) -> list[dict]:
    """이 회사에서 나가는 관계(공개만). 행: {"relation", "object_name", "object_cik", "fiscal_year", "share", "quote", "source_url"}"""
    rows = conn.execute(
        """
        SELECT r.*, f.document
        FROM company c
        JOIN relation r ON r.cik = c.cik
        JOIN filing f ON f.accession = r.accession
        WHERE upper(c.ticker) = upper(%s) AND r.visibility = 'public'
        ORDER BY r.relation, r.fiscal_year DESC, r.object_name NULLS LAST, r.share
        """,
        (ticker,),
    ).fetchall()
    keys = ("relation", "object_name", "object_cik", "fiscal_year", "share", "quote")
    return [
        {**{k: r[k] for k in keys}, "source_url": archive_url(r["cik"], r["accession"], r["document"])} for r in rows
    ]


def watchlist(conn) -> list[dict]:
    """켜진 관심 종목, 티커 순. 행: {"ticker", "name", "added", "note", "last_filed"(받아 둔 마지막 공시 날짜, 없으면 None)}"""
    return conn.execute(
        """
        SELECT c.ticker, c.name, w.added, w.note, max(f.filed) AS last_filed
        FROM watch w
        JOIN company c ON c.cik = w.cik
        LEFT JOIN filing_company fc ON fc.cik = c.cik
        LEFT JOIN filing f ON f.accession = fc.accession
        WHERE w.active
        GROUP BY c.cik, w.cik
        ORDER BY c.ticker
        """
    ).fetchall()


def whats_new(conn, since: date) -> dict:
    """켜진 관심 종목에 since 이후 제출된 것, 최신 먼저.
    {"filings": [{"ticker", "filed", "form", "items", "url"}] (Form 4 빼고),
     "trades": [{"ticker", "filed", "traded", "owner_name", "title", "code", "shares", "price", "plan_10b5_1", "url"}]}"""
    rows = conn.execute(
        """
        SELECT c.cik, c.ticker, f.accession, f.document, f.filed, f.form, f.items
        FROM watch w
        JOIN company c ON c.cik = w.cik
        JOIN filing_company fc ON fc.cik = c.cik
        JOIN filing f ON f.accession = fc.accession
        WHERE w.active AND f.filed >= %s
        ORDER BY f.filed DESC, c.ticker, f.accession DESC
        """,
        (since,),
    ).fetchall()
    url = {r["accession"]: archive_url(r["cik"], r["accession"], r["document"]) for r in rows}
    by = {r["accession"]: r for r in rows}
    trades = conn.execute(
        "SELECT * FROM insider_trade WHERE accession = ANY(%s) ORDER BY traded DESC, accession DESC, seq",
        ([a for a, r in by.items() if r["form"] == "4"],),
    ).fetchall()
    keys = ("traded", "owner_name", "title", "code", "shares", "price", "plan_10b5_1")
    return {
        "filings": [
            {"ticker": r["ticker"], "filed": r["filed"], "form": r["form"], "items": r["items"], "url": url[r["accession"]]}
            for r in rows
            if r["form"] != "4"
        ],
        "trades": [
            {"ticker": by[t["accession"]]["ticker"], "filed": by[t["accession"]]["filed"], **{k: t[k] for k in keys},
             "url": url[t["accession"]]}
            for t in trades
        ],
    }

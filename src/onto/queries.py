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


def graph(conn, per_link: int = 5) -> dict:
    """공개 화면의 그래프용: SEC에 공개된 사실만(매매 계획 장부는 여기 없다).
    {"nodes": [{"id", "kind"('company'|'person'|'customer'), "label", ...}], "links": [{"source", "target", "kind", ...}]}
    - company 점: "ticker", "name", "filings"(공시 수), "last_filed"
    - person 점(임원 · 대주주): "title". 회사와의 선(kind 'insider') 하나에 그 사람의 거래를 묶는다:
      "count", "last", "trades"(최근 per_link건: {"traded", "code", "shares", "price", "plan_10b5_1", "url"})
    - 큰 고객 선(kind 'customer'): 회사 → 고객. "years": [{"fiscal_year", "share", "quote", "url"}] 최신 해 먼저.
      고객이 그래프의 회사면 그 회사 점으로, 이름만 있으면 customer 점으로, 이름을 안 밝혔으면
      가장 최근 해의 것만 '이름 미공개 고객' 점으로(해마다 같은 고객인지 원문으로는 알 수 없다)"""
    nodes: dict[str, dict] = {}
    links: dict[tuple, dict] = {}
    for c in conn.execute(
        """
        SELECT c.cik, c.ticker, c.name, count(fc.accession) AS filings, max(f.filed) AS last_filed
        FROM company c
        LEFT JOIN filing_company fc ON fc.cik = c.cik
        LEFT JOIN filing f ON f.accession = fc.accession
        GROUP BY c.cik ORDER BY c.cik
        """
    ):
        nodes[f"c{c['cik']}"] = {
            "id": f"c{c['cik']}",
            "kind": "company",
            "label": c["ticker"] or c["name"],
            "ticker": c["ticker"],
            "name": c["name"],
            "filings": c["filings"],
            "last_filed": c["last_filed"],
        }
    for t in conn.execute(
        """
        SELECT fc.cik, f.document, t.*
        FROM insider_trade t
        JOIN filing f ON f.accession = t.accession
        JOIN filing_company fc ON fc.accession = f.accession
        ORDER BY t.traded DESC, t.accession DESC, t.seq
        """
    ):
        pid, cid = f"p{t['owner_cik']}", f"c{t['cik']}"
        nodes.setdefault(pid, {"id": pid, "kind": "person", "label": t["owner_name"], "title": t["title"]})
        link = links.setdefault(
            (pid, cid), {"source": pid, "target": cid, "kind": "insider", "count": 0, "last": t["traded"], "trades": []}
        )
        link["count"] += 1
        if len(link["trades"]) < per_link:
            trade = {k: t[k] for k in ("traded", "code", "shares", "price", "plan_10b5_1")}
            link["trades"].append({**trade, "url": archive_url(t["cik"], t["accession"], t["document"])})
    rows = conn.execute(
        """
        SELECT r.*, f.document, max(r.fiscal_year) OVER (PARTITION BY r.cik) AS latest
        FROM relation r JOIN filing f ON f.accession = r.accession
        WHERE r.visibility = 'public' AND r.relation = 'has_customer'
        ORDER BY r.cik, r.fiscal_year DESC, r.object_name NULLS LAST, r.share
        """
    ).fetchall()
    for i, r in enumerate(rows):
        cid = f"c{r['cik']}"
        if r["object_cik"] is not None:
            oid = f"c{r['object_cik']}"
        elif r["object_name"]:
            oid = "n" + re.sub(r"[^A-Z0-9]+", "-", r["object_name"].upper()).strip("-")
            nodes.setdefault(oid, {"id": oid, "kind": "customer", "label": r["object_name"]})
        elif r["fiscal_year"] == r["latest"]:
            oid = f"u{r['cik']}-{i}"
            label = "이름 미공개 고객" + (f" ({r['share']})" if r["share"] else "")
            nodes[oid] = {"id": oid, "kind": "customer", "label": label, "unnamed": True}
        else:
            continue
        link = links.setdefault((cid, oid), {"source": cid, "target": oid, "kind": "customer", "years": []})
        year = {k: r[k] for k in ("fiscal_year", "share", "quote")}
        link["years"].append({**year, "url": archive_url(r["cik"], r["accession"], r["document"])})
    return {"nodes": list(nodes.values()), "links": list(links.values())}

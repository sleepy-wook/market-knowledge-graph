"""MCP 도구가 부를 읽기 함수. 모두 dict 목록(또는 dict)을 돌려준다."""

import re
from datetime import date, timedelta
from decimal import Decimal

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
            {
                "ticker": r["ticker"],
                "filed": r["filed"],
                "form": r["form"],
                "items": r["items"],
                "url": url[r["accession"]],
            }
            for r in rows
            if r["form"] != "4"
        ],
        "trades": [
            {
                "ticker": by[t["accession"]]["ticker"],
                "filed": by[t["accession"]]["filed"],
                **{k: t[k] for k in keys},
                "url": url[t["accession"]],
            }
            for t in trades
        ],
    }


CHECK_ROWS = 8  # 종목마다 공시 · 이야기 줄을 이만큼까지
MOVED = 0.5  # 그래프의 움직임(평소 움직임 대비, 0~1)이 이 이상인 지표를 '움직인 지표'로 본다
NOT_READ = "잔고를 아직 읽지 않았습니다."


def mine(conn, today: date) -> dict:
    """내 종목 한 장(공개 화면 /plans 맨 위): today까지의 마지막 portfolio_day + 움직인 지표 × 내 종목.
    {"day"(저장한 날, 없으면 null), "reason"(없을 때 이유), "holdings": [{"ticker", "name", "weight", "day_pct",
     "vs_avg_pct", "to_stop_pct"}], "cash_pct"(달러 현금), "top1", "top3", "n_eff", "pairs", "loose", "unpriced",
     "moved": [{"ticker", "indicator", "unit", "change", "move", "quote", "said", "url"}]}
    moved: 그래프 움직임이 MOVED 이상인 지표 중 내 종목의 최근 10-K가 영향받는다고 쓴 것(인용 · 링크 그대로). %와 출처만 나간다."""
    from onto import graph

    row = conn.execute(
        "SELECT day, body FROM portfolio_day WHERE day <= %s ORDER BY day DESC LIMIT 1", (today,)
    ).fetchone()
    if row is None:
        return {"day": None, "reason": NOT_READ, "holdings": [], "pairs": [], "moved": []}
    body = row["body"]
    names = {
        r["ticker"].upper(): r
        for r in conn.execute(
            "SELECT cik, ticker, name FROM company WHERE upper(ticker) = ANY(%s)",
            ([h["ticker"] for h in body["holdings"]],),
        ).fetchall()
    }
    for h in body["holdings"]:
        h["name"] = names[h["ticker"]]["name"] if h["ticker"] in names else None
    who = {f"company:{c['cik']}": t for t, c in names.items()}
    moved = []
    if who:
        g = graph.read(conn, today)
        nodes = {n["id"]: n for n in g["nodes"]}
        for x in g["links"]:
            n = nodes.get(x["from"])
            if x["kind"] == "exposure" and x["to"] in who and n and n["parts"]["move"] >= MOVED:
                moved.append({
                    "ticker": who[x["to"]], "indicator": n["label"], "unit": n["unit"], "change": n["change"],
                    "move": n["parts"]["move"], "quote": x["quote"], "said": x["stated"], "url": x["url"],
                })  # fmt: skip
    moved.sort(key=lambda m: (-m["move"], m["ticker"], m["indicator"]))
    return {"day": row["day"], "reason": None, **body, "moved": moved}


def _pct(a, b) -> str | None:
    """a가 b보다 몇 % 위인가(소수 한 자리 문자열). 값이 없으면 None."""
    if not a or not b:
        return None
    return str(round((Decimal(a) / Decimal(b) - 1) * 100, 1) + 0)  # + 0: -0.0을 0.0으로


def _value_at(points: list, d: date):
    """d까지 알려진 마지막 값. points: flow.read의 [알려진 날, 화면에 보이는 값](물가는 전년 대비 %로 바꾼 값)."""
    v = None
    for known, value in points:
        if known > d:
            break
        v = value
    return v


def check(conn, today: date, held: dict | None = None, days: int = 30) -> list[dict]:
    """내 종목 점검: 살아 있는 계획 종목과 잔고 종목(held)을 합쳐, 종목마다 기준일(since) 뒤에 생긴 사실과 가격 위치.
    held: {티커: {"avg" 평균 매입가, "now" 현재가(없으면 0)}} (KIS 잔고. 없으면 계획 종목만). 수량 · 금액은 받지도 내보내지도 않는다.
    기준일: 계획이 있으면 계획을 정한 날, 없으면 today - days.
    행: {"ticker", "name", "in_graph", "held", "since", "plan"(entry · stop · target · reason · status · created · bought, 없으면 null),
         "price": {"now", "avg", "vs_avg_pct", "to_stop_pct", "to_target_pct"}(아는 것만),
         "filings"(8-K · 10-Q · 10-K), "stories"(제목에 이 회사 이름이 나온 이야기 줄), "fed"(그 사이 연준 결정),
         "exposures"(최근 10-K가 영향받는다고 쓴 지표: 인용문 · 기준일 값 · 지금 값 · 변화), "last_earnings"(마지막 8-K 2.02 날)}"""
    from onto.flow import read as flow_read
    from onto.plans import list_plans

    held = {k.upper(): v for k, v in (held or {}).items()}
    plans = {p["ticker"].upper(): p for p in list_plans(conn, "open") if p["ticker"]}
    fed = conn.execute("SELECT happened, title, url FROM event WHERE kind = 'fomc' ORDER BY happened DESC").fetchall()
    shown = {s["id"]: s["points"] for s in flow_read(conn, today, since=date(1900, 1, 1))["series"]}
    out = []
    for t in sorted(set(plans) | set(held)):
        p, h = plans.get(t), held.get(t) or {}
        since = p["created"] if p else today - timedelta(days=days)
        c = conn.execute("SELECT cik, ticker, name FROM company WHERE upper(ticker) = %s", (t,)).fetchone()
        now, avg = h.get("now") or None, h.get("avg") or (p["bought"] if p else None)
        price = {"now": now, "avg": avg, "vs_avg_pct": _pct(now, avg)}
        if p:
            price |= {"to_stop_pct": _pct(p["stop"], now), "to_target_pct": _pct(p["target"], now)}
        row = {
            "ticker": t, "name": c["name"] if c else (p["name"] if p else None), "in_graph": c is not None,
            "held": t in held, "since": since,
            "plan": {k: p[k] for k in ("entry", "stop", "target", "reason", "status", "created", "bought")} if p else None,
            "price": {k: v for k, v in price.items() if v is not None},
            "filings": [], "stories": [], "exposures": [], "last_earnings": None,
            "fed": [{"date": f["happened"], "title": f["title"], "url": f["url"]} for f in fed if f["happened"] >= since],
        }  # fmt: skip
        if c:
            row["filings"] = recent_filings(conn, t, since, ("8-K", "10-Q", "10-K"))[:CHECK_ROWS]
            row["stories"] = conn.execute(
                "SELECT l.day, l.title, l.headline, l.source, l.url FROM story s JOIN story_line l ON l.story_id = s.id "
                "WHERE (%s = ANY(s.ciks) OR %s = ANY(s.tickers)) AND l.day >= %s ORDER BY l.day DESC LIMIT %s",
                (c["cik"], t, since, CHECK_ROWS),
            ).fetchall()
            earn = conn.execute(
                "SELECT max(f.filed) AS d FROM filing f JOIN filing_company fc USING (accession) "
                "WHERE fc.cik = %s AND f.form = '8-K' AND '2.02' = ANY(f.items)",
                (c["cik"],),
            ).fetchone()
            row["last_earnings"] = earn["d"]
            for e in conn.execute(
                """
                SELECT e.series_id, s.name, s.unit, e.strength, e.quote, f.filed, f.accession, f.document
                FROM exposure e JOIN series s ON s.id = e.series_id JOIN filing f ON f.accession = e.accession
                WHERE e.cik = %s AND f.filed = (SELECT max(f2.filed) FROM exposure e2 JOIN filing f2 USING (accession) WHERE e2.cik = %s)
                ORDER BY e.strength DESC, e.series_id
                """,
                (c["cik"], c["cik"]),
            ).fetchall():
                pts = shown.get(e["series_id"], [])
                then, cur = _value_at(pts, since), _value_at(pts, today)
                row["exposures"].append({
                    "indicator": e["name"], "unit": e["unit"], "strength": e["strength"], "quote": e["quote"],
                    "said": e["filed"], "url": archive_url(c["cik"], e["accession"], e["document"]),
                    "then": then, "now": cur, "change": None if then is None or cur is None else round(cur - then, 2),
                })  # fmt: skip
        out.append(row)
    return out

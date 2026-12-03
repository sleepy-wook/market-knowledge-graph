"""회사 하나를 그래프에 넣기."""

import json
import re
from datetime import date

from onto.extract import EXPOSURE_TARGETS, extract_customers, extract_exposures, html_to_text
from onto.parse import parse_form4, parse_submissions
from onto.sec import TICKERS_URL, submissions_url

# 회사 이름 맞추기: 10-K의 'Company Limited'와 SEC 목록의 'CO LTD'를 같게 본다
_SUFFIX = {"COMPANY": "CO", "LIMITED": "LTD", "CORPORATION": "CORP", "INCORPORATED": "INC"}


def name_key(name: str) -> str:
    words = re.sub(r"[^A-Z0-9]+", " ", name.upper()).split()
    return " ".join(_SUFFIX.get(w, w) for w in words)


def _run(conn, sql: str, params) -> int:
    """한 줄 넣고, 실제로 들어간 줄 수(규칙에 걸려 건너뛰면 0)를 돌려준다."""
    return conn.execute(sql, params).rowcount


def _upsert_company(conn, cik: int, ticker: str | None, name: str) -> int:
    # 처음이면 넣고, 티커 · 이름이 바뀌었을 때만 고친다(같으면 0줄 → 두 번째 실행에서 늘지 않음)
    return _run(
        conn,
        "INSERT INTO company (cik, ticker, name) VALUES (%s, %s, %s) "
        "ON CONFLICT (cik) DO UPDATE SET ticker = EXCLUDED.ticker, name = EXCLUDED.name "
        "WHERE (company.ticker, company.name) IS DISTINCT FROM (EXCLUDED.ticker, EXCLUDED.name)",
        (cik, ticker, name),
    )


def add_company(conn, ticker: str, fetch, llm, since: date) -> dict:
    """ticker의 회사 · 공시 · 임원 매매(since 이후 Form 4) · 최신 10-K의 큰 고객 관계를 넣는다.

    - fetch(url) -> bytes, llm(prompt) -> str (테스트는 가짜를 넘긴다)
    - 큰 고객은 회사 노드로 만들되 그 회사의 공시는 받지 않는다(물어본 회사만 받는 원칙)
      SEC 티커 목록에 있는 회사면 cik를 이어 붙인다(이름이 달라도: 'Company Limited' vs 'CO LTD')
    - 최신 10-K에서 회사가 "금리 · 물가 · 에너지 · 환율에 영향받는다"고 쓴 문장도 뽑는다(그 지표가 DB에 있을 때만 들어간다)
    - 두 번 돌려도 줄이 늘지 않는다. 이미 넣은 Form 4와 이미 뽑은 10-K는 다시 받지 않는다(AI 비용도 0)
    돌려주는 값: {"inserted": {"companies", "former_names", "filings", "insider_trades", "relations"}, "rejected": n}
    """
    n = dict.fromkeys(("companies", "former_names", "filings", "insider_trades", "relations", "exposures"), 0)
    rejected = 0

    # 1. 티커 → cik (SEC 전체 목록)
    listed = json.loads(fetch(TICKERS_URL)).values()
    by_ticker = {c["ticker"].upper(): c for c in listed}
    by_name: dict[str, dict] = {}
    for c in listed:  # 한 회사에 티커가 여럿이면(TSM, TSMWF) 목록에 먼저 나온 것이 주 티커
        by_name.setdefault(name_key(c["title"]), c)
    if ticker.upper() not in by_ticker:
        raise ValueError(f"SEC 티커 목록에 없음: {ticker}")
    cik = by_ticker[ticker.upper()]["cik_str"]

    # 2. 회사 · 옛 이름 · 공시
    company, filings = parse_submissions(json.loads(fetch(submissions_url(cik))))
    n["companies"] += _upsert_company(conn, cik, ticker.upper(), company["name"])
    for f in company["former"]:
        n["former_names"] += _run(
            conn,
            "INSERT INTO company_former_name (cik, name, valid_from, valid_to) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            (cik, f["name"], f["valid_from"], f["valid_to"]),
        )
    for f in filings:
        n["filings"] += _run(
            conn,
            "INSERT INTO filing (accession, form, filed, items, document) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            (f["accession"], f["form"], f["filed"], f["items"], f["document"]),
        )
        _run(
            conn,
            "INSERT INTO filing_company (accession, cik) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (f["accession"], cik),
        )

    # 3. 임원 매매: since 이후 Form 4 중 아직 안 넣은 것만 받는다
    done = {r["accession"] for r in conn.execute("SELECT DISTINCT accession FROM insider_trade")}
    for f in filings:
        if f["form"] != "4" or f["filed"] < since or f["accession"] in done:
            continue
        for t in parse_form4(fetch(f["url"])):
            n["insider_trades"] += _run(
                conn,
                "INSERT INTO insider_trade (accession, seq, owner_name, owner_cik, title, code, shares, price, "
                "traded, plan_10b5_1) VALUES (%(accession)s, %(seq)s, %(owner_name)s, %(owner_cik)s, %(title)s, "
                "%(code)s, %(shares)s, %(price)s, %(traded)s, %(plan_10b5_1)s) ON CONFLICT DO NOTHING",
                {"accession": f["accession"], **t},
            )

    # 4. 큰 고객: 최신 10-K 하나. 이미 뽑은 10-K면 건너뛴다
    tenks = sorted((f for f in filings if f["form"] == "10-K"), key=lambda f: f["filed"])
    if tenks:
        tenk = tenks[-1]
        text = None

        def body() -> str:  # 10-K는 필요할 때 한 번만 받는다
            nonlocal text
            text = text or html_to_text(fetch(tenk["url"]).decode("utf-8", "replace"))
            return text

        already = conn.execute("SELECT 1 FROM relation WHERE accession = %s LIMIT 1", (tenk["accession"],)).fetchone()
        if not already:
            kept, bad = extract_customers(body(), llm)
            rejected = len(bad)
            for fact in kept:
                obj = by_name.get(name_key(fact["name"])) if fact["name"] else None
                if obj:  # 고객 회사는 노드만(그 회사 공시는 받지 않음)
                    n["companies"] += _run(
                        conn,
                        "INSERT INTO company (cik, ticker, name) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        (obj["cik_str"], obj["ticker"], obj["title"]),
                    )
                n["relations"] += _run(
                    conn,
                    "INSERT INTO relation (cik, relation, object_name, object_cik, fiscal_year, share, quote, "
                    "accession, visibility, extracted_by) VALUES (%s, 'has_customer', %s, %s, %s, %s, %s, %s, "
                    "'public', %s) ON CONFLICT DO NOTHING",
                    (
                        cik,
                        fact["name"],
                        obj["cik_str"] if obj else None,
                        fact["fiscal_year"],
                        fact["share"],
                        fact["quote"],
                        tenk["accession"],
                        getattr(llm, "model", "unknown"),
                    ),
                )

        # 5. 영향받는 지표: 같은 10-K. 지표가 아직 없으면(flow-sync 전) 건너뛰고 다음에 뽑는다
        have = {r["id"] for r in conn.execute("SELECT id FROM series")} & set(EXPOSURE_TARGETS)
        done = conn.execute("SELECT 1 FROM exposure WHERE accession = %s LIMIT 1", (tenk["accession"],)).fetchone()
        if have and not done:
            kept, bad = extract_exposures(body(), llm)
            rejected += len(bad)
            for e in kept:
                if e["series"] in have:
                    n["exposures"] += _run(
                        conn,
                        "INSERT INTO exposure (cik, series_id, strength, quote, accession, extracted_by) "
                        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                        (
                            cik,
                            e["series"],
                            e["strength"],
                            e["quote"],
                            tenk["accession"],
                            getattr(llm, "model", "unknown"),
                        ),
                    )

    conn.commit()
    return {"inserted": n, "rejected": rejected}

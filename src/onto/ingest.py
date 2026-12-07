"""회사 하나를 그래프에 넣기, 관심 종목을 매일 채우기."""

import json
import re
from collections import Counter
from datetime import date, timedelta

from onto.extract import EXPOSURE_TARGETS, check_exposure, extract_customers, extract_exposures, html_to_text
from onto.flow import MEANING
from onto.parse import parse_form4, parse_submissions
from onto.sec import TICKERS_URL, submissions_url

# 회사 이름 맞추기: 10-K의 'Company Limited'와 SEC 목록의 'CO LTD'를 같게 본다
MAX_WATCH = 20  # 켜진 관심 종목 수(12-05 사용자 결정)
FORM4_DAYS = 90  # refresh가 거슬러 받는 Form 4 기간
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


def judge_exposures(conn, llm) -> int:
    """판정 전(verdict NULL)인 10-K 인용마다 그 지표에 회사가 영향받는다고 말하는지 AI에게 묻고 적는다(그래프는 예인 것만 긋는다).
    답이 깨진 줄은 판정 전으로 남는다(다음에 다시 묻는다). 돌려주는 값: 판정한 줄 수."""
    done = 0
    for r in conn.execute("SELECT cik, series_id, accession, quote FROM exposure WHERE verdict IS NULL").fetchall():
        verdict = check_exposure(r["quote"], MEANING[r["series_id"]], llm)
        if verdict is not None:
            done += _run(
                conn,
                "UPDATE exposure SET verdict = %s WHERE cik = %s AND series_id = %s AND accession = %s",
                (verdict, r["cik"], r["series_id"], r["accession"]),
            )
    conn.commit()
    return done


def watch_add(conn, ticker: str, fetch, today: date, note: str | None = None) -> str:
    """관심 종목에 넣는다(공시는 다음 refresh가 받는다). 'added' 새로 | 'back' 뺐던 것을 다시 켬 | 'same' 이미 있음.
    켜진 종목이 MAX_WATCH개면 ValueError. 그래프에 없는 회사는 SEC 티커 목록에서 찾아 회사 줄만 만든다."""
    from onto.plans import ensure_company  # plans가 이 파일을 불러 쓰므로 여기서 부른다

    cik = ensure_company(conn, ticker, fetch)["cik"]
    row = conn.execute("SELECT active FROM watch WHERE cik = %s", (cik,)).fetchone()
    if row and row["active"]:
        return "same"
    if conn.execute("SELECT count(*) AS n FROM watch WHERE active").fetchone()["n"] >= MAX_WATCH:
        raise ValueError(f"관심 종목은 {MAX_WATCH}개까지다. 하나를 빼고 넣어야 한다")
    conn.execute(
        "INSERT INTO watch (cik, added, note) VALUES (%s, %s, %s) "
        "ON CONFLICT (cik) DO UPDATE SET active = true, note = coalesce(EXCLUDED.note, watch.note)",
        (cik, today, note),
    )
    return "back" if row else "added"


def watch_remove(conn, ticker: str) -> bool:
    """수집만 멈춘다(모은 자료는 남는다). 켜져 있던 종목이면 True."""
    return bool(
        _run(
            conn,
            "UPDATE watch w SET active = false FROM company c WHERE c.cik = w.cik AND upper(c.ticker) = upper(%s) "
            "AND w.active",
            (ticker,),
        )
    )


def refresh(conn, fetch, llm, today: date, held=()) -> dict:
    """held(보유 종목 티커)를 관심 종목에 넣고, 켜진 관심 종목마다 add_company를 한 번씩 돌린다.
    한 번이라도 관심 종목이었던 회사(사용자가 뺀 것 포함)는 held에 있어도 다시 넣지 않는다.
    한 종목이 실패해도 나머지는 계속한다. SEC 티커 목록은 한 번만 받는다.
    돌려주는 값: {"watched", "inserted": {...}, "rejected", "notes": [편입 한 줄씩], "failed": ["TICKER: 이유"]}"""
    memo: dict[str, bytes] = {}

    def once(url: str) -> bytes:
        if url != TICKERS_URL:
            return fetch(url)
        if url not in memo:
            memo[url] = fetch(url)
        return memo[url]

    notes, failed, total, rejected = [], [], Counter(), 0
    known = {
        r["ticker"].upper()
        for r in conn.execute("SELECT c.ticker FROM watch w JOIN company c USING (cik) WHERE c.ticker IS NOT NULL")
    }
    for t in sorted({t.upper() for t in held} - known):
        try:
            watch_add(conn, t, once, today, note="보유(자동)")
            conn.commit()
            notes.append(f"{t} 보유라 넣음")
        except ValueError as e:
            conn.rollback()
            notes.append(f"{t} 못 넣음: {e}")
    rows = conn.execute(
        "SELECT c.ticker FROM watch w JOIN company c USING (cik) WHERE w.active AND c.ticker IS NOT NULL ORDER BY 1"
    ).fetchall()
    for r in rows:
        try:
            stats = add_company(conn, r["ticker"], once, llm, today - timedelta(days=FORM4_DAYS))
            total.update(stats["inserted"])
            rejected += stats["rejected"]
        except Exception as e:  # noqa: BLE001 한 종목의 어떤 실패도 나머지를 막지 않는다
            conn.rollback()
            failed.append(f"{r['ticker']}: {type(e).__name__}: {e}"[:200])
    return {"watched": len(rows), "inserted": dict(total), "rejected": rejected, "notes": notes, "failed": failed}

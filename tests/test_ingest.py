"""과제 3 · 4 · 5: DB에 넣고 꺼내기, 마일스톤 9: 관심 종목. Postgres(ONTO_TEST_DSN)가 필요하다."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import make_llm

from onto.ingest import FORM4_DAYS, MAX_WATCH, add_company, refresh, watch_add, watch_remove
from onto.queries import find_company, insider_trades, recent_filings, relations, watchlist
from onto.sec import TICKERS_URL

SINCE = date(2026, 11, 1)
TODAY = SINCE + timedelta(days=FORM4_DAYS)  # refresh가 녹화해 둔 Form 4(11월 1일부터)만 받게 되는 날


@pytest.fixture
def loaded(db, fake_fetch):
    stats = add_company(db, "KLAC", fake_fetch, make_llm("customers_good"), SINCE)
    return db, stats


def test_filings(loaded):
    db, _ = loaded
    rows = recent_filings(db, "KLAC", since=date(2026, 7, 1))
    assert [(r["filed"], r["items"]) for r in rows] == [
        (date(2026, 11, 6), ["5.07", "8.01", "9.01"]),
        (date(2026, 10, 28), ["2.02", "9.01"]),
        (date(2026, 8, 6), ["8.01", "9.01"]),
        (date(2026, 7, 28), ["2.02", "9.01"]),
    ]
    assert rows[1]["url"].endswith("/000031920126000032/klac-20261028.htm")


def test_insider_trades(loaded):
    db, _ = loaded
    rows = insider_trades(db, "KLAC", since=SINCE)
    assert len(rows) == 9
    sale = rows[0]
    assert (sale["owner_name"], sale["code"], sale["shares"], sale["price"], sale["plan_10b5_1"]) == (
        "WALLACE RICHARD P",
        "S",
        Decimal(72014),
        Decimal("149.02"),
        True,
    )
    assert sum(r["code"] == "A" for r in rows) == 8


def test_customer_relation_resolved_to_sec_company(loaded):
    db, _ = loaded
    named = [r for r in relations(db, "KLAC") if r["object_name"]]
    assert {r["fiscal_year"] for r in named} == {2024, 2025, 2026}
    r = named[0]
    # 10-K의 'Taiwan Semiconductor Manufacturing Company Limited' = SEC 목록의 'TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD'
    assert r["relation"] == "has_customer" and r["object_cik"] == 1046179
    assert r["source_url"].endswith("klac-20260630.htm") and "more than 10% of total revenues" in r["quote"]


def test_customer_is_node_without_its_own_filings(loaded):
    db, _ = loaded
    assert find_company(db, "TSM")["cik"] == 1046179
    assert recent_filings(db, "TSM", since=date(2000, 1, 1), forms=("6-K", "8-K")) == []


def test_find_by_old_name_and_case(loaded):
    db, _ = loaded
    assert find_company(db, "KLA-Tencor")["ticker"] == "KLAC"
    assert find_company(db, "klac")["cik"] == 319201
    assert find_company(db, "없는회사") is None


def test_second_run_adds_nothing(loaded, fake_fetch):
    db, first = loaded
    assert first["inserted"]["filings"] == 120 and first["inserted"]["insider_trades"] == 9
    again = add_company(db, "KLAC", fake_fetch, make_llm("customers_good"), SINCE)
    assert all(n == 0 for n in again["inserted"].values()), again


def test_only_needed_requests(loaded, fake_fetch):
    # 녹화에 없는 주소를 요청했다면 FakeFetch가 이미 실패시켰다. 여기서는 Form 4를 since 이후 것만 받았는지 본다
    assert sum("ownership.xml" in u for u in fake_fetch.calls) == 9


def test_watch_twice_is_one_line_and_a_removed_one_comes_back(db, fake_fetch):
    assert watch_add(db, "klac", fake_fetch, TODAY, note="장비주") == "added"
    assert watch_add(db, "KLAC", fake_fetch, TODAY) == "same"
    assert [(r["ticker"], r["note"], r["last_filed"]) for r in watchlist(db)] == [("KLAC", "장비주", None)]
    assert watch_remove(db, "KLAC") and not watch_remove(db, "KLAC") and watchlist(db) == []
    assert watch_add(db, "KLAC", fake_fetch, TODAY) == "back"
    assert [(r["ticker"], r["note"]) for r in watchlist(db)] == [("KLAC", "장비주")]


def test_the_watch_after_the_cap_is_refused(db, fake_fetch):
    for i in range(MAX_WATCH):
        db.execute("INSERT INTO company (cik, ticker, name) VALUES (%s, %s, %s)", (i + 1, f"T{i}", f"T{i} INC"))
        db.execute("INSERT INTO watch (cik, added) VALUES (%s, %s)", (i + 1, TODAY))
    with pytest.raises(ValueError, match="20개까지"):
        watch_add(db, "KLAC", fake_fetch, TODAY)
    assert watch_remove(db, "T0")  # 뺀 종목은 세지 않는다
    assert watch_add(db, "KLAC", fake_fetch, TODAY) == "added"


def test_refresh_fills_the_watched_and_a_second_run_costs_nothing(db, fake_fetch):
    watch_add(db, "KLAC", fake_fetch, TODAY)
    llm = make_llm("customers_good")
    first = refresh(db, fake_fetch, llm, TODAY)
    assert (first["watched"], first["inserted"]["filings"], first["inserted"]["insider_trades"]) == (1, 120, 9)
    assert first["failed"] == [] and watchlist(db)[0]["last_filed"] >= date(2026, 11, 6)
    asked, fetched = len(llm.prompts), len(fake_fetch.calls)
    again = refresh(db, fake_fetch, llm, TODAY)
    assert not any(again["inserted"].values()) and len(llm.prompts) == asked
    assert fake_fetch.calls[fetched:].count(TICKERS_URL) == 1


def test_refresh_goes_on_when_one_company_fails(db, fake_fetch):
    watch_add(db, "KLAC", fake_fetch, TODAY)
    watch_add(db, "NVDA", fake_fetch, TODAY)  # NVDA의 공시 목록은 녹화에 없다 → 받다가 실패한다
    out = refresh(db, fake_fetch, make_llm("customers_good"), TODAY)
    assert out["inserted"]["filings"] == 120 and len(out["failed"]) == 1 and out["failed"][0].startswith("NVDA: ")


def test_holdings_join_the_watch_but_a_removed_one_stays_out(db, fake_fetch):
    out = refresh(db, fake_fetch, make_llm("customers_good"), TODAY, held=["klac", "ZZZZ"])
    assert out["notes"][0] == "KLAC 보유라 넣음" and out["notes"][1].startswith("ZZZZ 못 넣음")
    assert (out["watched"], out["inserted"]["filings"]) == (1, 120)
    watch_remove(db, "KLAC")
    again = refresh(db, fake_fetch, make_llm("customers_good"), TODAY, held=["KLAC"])
    assert (again["watched"], again["notes"]) == (0, [])

"""과제 3 · 4 · 5: DB에 넣고 꺼내기. Postgres(ONTO_TEST_DSN)가 필요하다.
과제 3 · 4를 끝내고 이 파일을 시작할 때 아래 pytestmark 줄을 지운다."""

from datetime import date

import pytest
from conftest import make_llm

from onto.ingest import add_company
from onto.queries import find_company, insider_trades, recent_filings, relations

pytestmark = pytest.mark.todo

SINCE = date(2026, 11, 1)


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
    assert (sale["owner"], sale["code"], sale["shares"], sale["price"], sale["plan_10b5_1"]) == (
        "WALLACE RICHARD P",
        "S",
        72014.0,
        149.02,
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

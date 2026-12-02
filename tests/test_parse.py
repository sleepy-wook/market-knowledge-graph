"""과제 3: SEC 응답 읽기."""

import json
from datetime import date
from decimal import Decimal

from conftest import FX

from onto.parse import parse_form4, parse_submissions

WALLACE = "sec/form4_0001193125-26-458307.xml"


def _subs():
    return parse_submissions(json.loads((FX / "sec/submissions_CIK0000319201.json").read_text(encoding="utf-8")))


def test_company_has_former_names():
    company, _ = _subs()
    assert company["cik"] == 319201 and company["name"] == "KLA CORP" and company["tickers"] == ["KLAC"]
    assert "KLA TENCOR CORP" in company["former_names"]


def test_filings():
    _, filings = _subs()
    assert len(filings) == 120
    q3 = next(f for f in filings if f["accession"] == "0000319201-26-000032")
    assert q3["form"] == "8-K" and q3["filed"] == date(2026, 10, 28) and q3["items"] == ["2.02", "9.01"]
    tenk = next(f for f in filings if f["form"] == "10-K")
    assert tenk["url"] == "https://www.sec.gov/Archives/edgar/data/319201/000031920126000027/klac-20260630.htm"
    assert next(f for f in filings if f["form"] == "10-Q")["items"] == []


def test_form4_url_drops_viewer_prefix():
    _, filings = _subs()
    f4 = next(f for f in filings if f["accession"] == "0001193125-26-458307")
    assert f4["url"] == "https://www.sec.gov/Archives/edgar/data/319201/000119312526458307/ownership.xml"


def test_form4_ceo_sale():
    [t] = parse_form4((FX / WALLACE).read_bytes())
    assert t == {
        "seq": 1,
        "owner_name": "WALLACE RICHARD P",
        "owner_cik": 1196898,
        "title": "President and CEO",
        "code": "S",
        "shares": Decimal(72014),
        "price": Decimal("149.02"),
        "traded": date(2026, 11, 10),
        "plan_10b5_1": True,
    }


def test_form4_director_award():
    [t] = parse_form4((FX / "sec/form4_0001193125-26-449752.xml").read_bytes())
    assert t["title"] == "Director" and t["code"] == "A" and t["plan_10b5_1"] is False
    assert t["shares"] == Decimal("1669.003") and t["price"] == Decimal(0)


def test_form4_missing_price_is_none_not_zero():
    xml = (FX / WALLACE).read_bytes().replace(b"<value>149.02</value>", b"")
    [t] = parse_form4(xml)
    assert t["price"] is None


def test_form4_old_layout_has_no_plan_flag():
    xml = (FX / WALLACE).read_bytes().replace(b"<aff10b5One>true</aff10b5One>", b"")
    [t] = parse_form4(xml)
    assert t["plan_10b5_1"] is None

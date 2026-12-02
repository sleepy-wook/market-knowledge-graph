"""과제 4: 10-K 큰 고객 뽑기와 인용 검증. 과제를 시작할 때 아래 pytestmark 줄을 지운다."""

import pytest
from conftest import FX, make_llm

from onto.extract import extract_customers, html_to_text, verify_quote

pytestmark = pytest.mark.todo

TSMC = "Taiwan Semiconductor Manufacturing Company Limited"


@pytest.fixture
def text():
    return html_to_text((FX / "sec/10k_klac_excerpt.html").read_text(encoding="utf-8"))


def test_text_joins_split_numbers(text):
    assert "one customer accounted for approximately 19% of total revenues." in text
    assert "<" not in text and "  " not in text


def test_verify_quote_tolerates_spacing_and_curly_quotes():
    src = "KLA Corporation (“KLA”) said   the  customer’s order grew."
    assert verify_quote('KLA Corporation ("KLA") said the customer\'s order grew.', src)
    assert not verify_quote("KLA Corporation said the customer's order shrank.", src)


def test_good_answer_all_kept(text):
    llm = make_llm("customers_good")
    kept, rejected = extract_customers(text, llm)
    assert rejected == []
    assert sorted(k["fiscal_year"] for k in kept if k["name"] == TSMC) == [2024, 2025, 2026]
    unnamed = [k for k in kept if k["name"] is None]
    assert len(unnamed) == 1 and unnamed[0]["share"] == "approximately 19%"
    assert "one customer accounted for approximately 19%" in llm.prompts[0]


def test_made_up_quote_rejected(text):
    kept, rejected = extract_customers(text, make_llm("customers_bad"))
    assert [k["name"] for k in kept] == [TSMC]
    assert [(r["name"], r["reason"]) for r in rejected] == [("Samsung Electronics Co., Ltd.", "quote_not_found")]

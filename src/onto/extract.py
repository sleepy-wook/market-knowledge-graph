"""10-K에서 큰 고객 뽑기: 글 정리 → AI → 인용 검증. (과제 4: 사용자 + Claude)

AI는 llm(prompt: str) -> str 함수로 받는다(테스트는 가짜, 실제는 Claude Haiku).
"""


def html_to_text(html: str) -> str:
    """태그를 없애고 공백을 하나로. 숫자와 %가 다른 태그에 나뉘어 있어도('19</span>%') 붙어서 나와야 한다."""
    raise NotImplementedError("과제 4")


def verify_quote(quote: str, text: str) -> bool:
    """인용문이 원문에 그대로 있는가. 공백 차이, 굽은 따옴표(’ “)와 곧은 따옴표 차이는 같은 것으로 본다.
    그 밖의 글자가 하나라도 다르면 False."""
    raise NotImplementedError("과제 4")


def extract_customers(text: str, llm) -> tuple[list[dict], list[dict]]:
    """(통과, 거절)을 돌려준다.

    llm에 원문을 주고 JSON {"facts": [{"name", "fiscal_year", "share", "quote"}]}을 받는다.
    quote가 verify_quote를 통과한 것만 '통과', 나머지는 '거절'(이유 "quote_not_found"를 reason에 붙임).
    name이 null인 사실(이름 없는 '한 고객 약 19%')도 통과에 남긴다 — 이름을 추론해 채우지 않는다.
    """
    raise NotImplementedError("과제 4")

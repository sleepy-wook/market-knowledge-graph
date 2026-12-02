"""10-K에서 큰 고객 뽑기: 글 정리 → AI → 인용 검증.

AI는 llm(prompt: str) -> str 함수로 받는다(테스트는 가짜, 실제는 Claude Haiku).
"""

import html
import json
import re

# 줄 · 칸을 나누는 태그는 공백으로, 글자 꾸밈 태그(span 등)는 그냥 지운다 → '19</span>%'가 '19%'로 붙는다
_BLOCK = re.compile(r"<\s*/?\s*(?:p|div|br|tr|td|th|li|ul|ol|table|h[1-6])\b[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})

# 큰 고객 이야기가 나올 만한 곳. 10-K 전체(수십만 자)를 보내지 않고 이 주변만 AI에 준다
_CUE = re.compile(r"accounted for|10% of (?:our )?(?:total|net) (?:revenues?|sales)", re.IGNORECASE)
WINDOW = 1500

PROMPT = """Below are excerpts from a company's annual report (10-K).
List every customer that the text says accounted for a stated share of the company's revenues.

Reply with JSON only, no other text:
{{"facts": [{{"name": str | null, "fiscal_year": int, "share": str, "quote": str}}]}}

Rules:
- One fact per customer per fiscal year.
- name: exactly as written in the text. If the text does not name the customer, use null. Never guess a name.
- share: the wording of the text, e.g. ">10%" or "approximately 19%".
- quote: one sentence copied EXACTLY from the text that supports the fact.
- If there are no such customers, reply {{"facts": []}}.

Text:
{text}
"""


def html_to_text(doc: str) -> str:
    """태그를 없애고 공백을 하나로. 숫자와 %가 다른 태그에 나뉘어 있어도('19</span>%') 붙어서 나와야 한다."""
    t = _TAG.sub("", _BLOCK.sub(" ", doc))
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.translate(_QUOTES)).strip()


def verify_quote(quote: str, text: str) -> bool:
    """인용문이 원문에 그대로 있는가. 공백 차이, 굽은 따옴표(’ “)와 곧은 따옴표 차이는 같은 것으로 본다.
    그 밖의 글자가 하나라도 다르면 False."""
    q = _norm(quote)
    return bool(q) and q in _norm(text)


def customer_excerpts(text: str) -> str:
    """고객 비중 문장 주변만 잘라 이어 붙인다(겹치는 구간은 합친다)."""
    spans: list[list[int]] = []
    for m in _CUE.finditer(text):
        a, b = max(0, m.start() - WINDOW), min(len(text), m.end() + WINDOW)
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    return "\n...\n".join(text[a:b] for a, b in spans)


def _json(answer: str) -> dict:
    """AI 답에서 JSON 부분만 읽는다(앞뒤 설명이나 ``` 울타리가 붙어 와도)."""
    return json.loads(answer[answer.index("{") : answer.rindex("}") + 1])


def extract_customers(text: str, llm) -> tuple[list[dict], list[dict]]:
    """(통과, 거절)을 돌려준다.

    llm에 원문을 주고 JSON {"facts": [{"name", "fiscal_year", "share", "quote"}]}을 받는다.
    quote가 verify_quote를 통과한 것만 '통과', 나머지는 '거절'(이유 "quote_not_found"를 reason에 붙임).
    name이 null인 사실(이름 없는 '한 고객 약 19%')도 통과에 남긴다 — 이름을 추론해 채우지 않는다.
    """
    excerpt = customer_excerpts(text)
    if not excerpt:
        return [], []
    kept, rejected = [], []
    for f in _json(llm(PROMPT.format(text=excerpt))).get("facts", []):
        fact = {
            "name": f.get("name") or None,
            "fiscal_year": int(f["fiscal_year"]),
            "share": f.get("share"),
            "quote": f.get("quote") or "",
        }
        if verify_quote(fact["quote"], text):
            kept.append(fact)
        else:
            rejected.append({**fact, "reason": "quote_not_found"})
    return kept, rejected

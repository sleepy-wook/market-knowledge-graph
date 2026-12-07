"""10-K에서 큰 고객, 그리고 회사가 영향받는다고 쓴 지표 뽑기: 글 정리 → AI → 인용 검증.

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


# 회사가 금리 · 물가 · 에너지 · 환율 이야기를 하는 곳. 위험 요인이 앞쪽에 있으므로 앞에서부터 상한까지만 보낸다
_MACRO_CUE = re.compile(
    r"interest rates?|inflation(?!\s+Reduction)|energy (?:prices|costs|supplies)|oil prices|"
    r"foreign currency|currency exchange|exchange rates?|U\.S\. dollar",
    re.IGNORECASE,
)
MACRO_WINDOW, MACRO_CAP = 500, 40_000
EXPOSURE_TARGETS = {
    "policy": "interest rates",
    "cpi": "inflation",
    "brent": "energy or oil prices",
    "dollar": "foreign currency exchange rates / the U.S. dollar",
}

EXPOSURE_PROMPT = """Below are excerpts from a company's annual report (10-K).
For each factor below, find where the company itself says the factor affects its business.

Factors (use these ids only, never invent one):
{targets}
Reply with JSON only, no other text:
{{"exposures": [{{"series": id, "strength": 1 | 2 | 3, "quote": str}}]}}

Rules:
- At most one entry per factor: the passage that states the effect most directly.
- strength 3: the text reports that the factor actually changed the company's results in a stated period.
- strength 2: the text says the company is exposed to the factor or describes how a change in it could affect the business.
- strength 1: the text only lists the factor among general conditions, without saying how it affects the company.
- quote: one sentence copied EXACTLY from the text that supports the entry.
- Leave out a factor the text does not mention. If none, reply {{"exposures": []}}.

Text:
{text}
"""


# 뽑을 때의 대상은 넓다(brent = "energy or oil prices") → ATI의 "에너지 비용(전기 · 가스)" 문장이 브렌트유 선이 됐다(12-07).
# 그래프에 선을 긋기 전에 그 문장이 정말 그 지표(flow.MEANING)에 회사가 영향받는다고 말하는지 따로 묻는다
CHECK_PROMPT = """Below is one sentence from a company's annual report (10-K), and a market indicator.
Does the sentence itself say that this indicator affects the company's business, costs or results?
Answer false if the sentence is about a related but different factor (for example electricity or natural gas costs when the
indicator is the price of crude oil), or only names the indicator without saying the company is affected.

Indicator: {meaning}
Sentence: {quote}

Reply with JSON only, no other text:
{{"affected": true | false}}
"""


def check_exposure(quote: str, meaning: str, llm) -> bool | None:
    """10-K 인용 한 문장이 그 지표에 회사가 영향받는다고 말하는가. 답이 깨지면 None(판정 전으로 둔다)."""
    try:
        answer = _json(llm(CHECK_PROMPT.format(meaning=meaning, quote=quote)))
    except ValueError:
        return None
    return answer.get("affected") if isinstance(answer.get("affected"), bool) else None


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


def _excerpts(text: str, cue: re.Pattern, window: int, cap: int | None = None) -> str:
    """cue가 나오는 곳 주변만 잘라 이어 붙인다(겹치는 구간은 합친다). cap이 있으면 앞에서부터 그 글자 수까지만."""
    spans: list[list[int]] = []
    for m in cue.finditer(text):
        a, b = max(0, m.start() - window), min(len(text), m.end() + window)
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    out = "\n...\n".join(text[a:b] for a, b in spans)
    return out[:cap] if cap else out


def customer_excerpts(text: str) -> str:
    """고객 비중 문장 주변만."""
    return _excerpts(text, _CUE, WINDOW)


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


def extract_exposures(text: str, llm) -> tuple[list[dict], list[dict]]:
    """회사가 "이 지표에 영향받는다"고 쓴 문장. (통과, 거절)을 돌려준다.
    통과: {"series"(EXPOSURE_TARGETS의 id), "strength"(1~3), "quote"}, 지표마다 하나(가장 센 것).
    거절 이유: unknown_series(목록에 없는 대상) · bad_strength · quote_not_found(인용문이 원문에 없음)."""
    excerpt = _excerpts(text, _MACRO_CUE, MACRO_WINDOW, MACRO_CAP)
    if not excerpt:
        return [], []
    targets = "".join(f"- {k}: {v}\n" for k, v in EXPOSURE_TARGETS.items())
    best: dict[str, dict] = {}
    rejected = []
    for e in _json(llm(EXPOSURE_PROMPT.format(targets=targets, text=excerpt))).get("exposures", []):
        e = {"series": e.get("series"), "strength": e.get("strength"), "quote": e.get("quote") or ""}
        if e["series"] not in EXPOSURE_TARGETS:
            rejected.append({**e, "reason": "unknown_series"})
        elif e["strength"] not in (1, 2, 3):
            rejected.append({**e, "reason": "bad_strength"})
        elif not verify_quote(e["quote"], text):
            rejected.append({**e, "reason": "quote_not_found"})
        elif e["strength"] > best.get(e["series"], {"strength": 0})["strength"]:
            best[e["series"]] = e
    return list(best.values()), rejected

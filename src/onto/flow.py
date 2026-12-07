"""원인 사슬 타임라인: 지표 · 사건 · 주장을 넣고, 어느 날짜 기준으로든 '그날까지 알려진 것'만 읽는다.

  지표  FRED 공개 CSV(키 없음). 원자료는 EIA · BLS · 연준의 공공 자료와 Coinbase(비트코인, 출처 표기)
  사건  연준 성명(fomc) · 물가 발표(cpi) · 뉴스(news: 손으로 넣은 것과 news.py가 고른 것. 제목 + 링크만)
  주장  출처가 말한 "A → B". 연준 성명에서는 AI가 뽑되, 이미 있는 점끼리만 잇고 인용문이 원문에 그대로 있을 때만 받는다
        코드가 만드는 주장(extracted_by 'rule'): 연준법 2A조(지표 → 연준법) · 성명의 결정 문장(연준 → 기준금리)
        · 성명 문장에 지표 이름이 나온 것(지표 → 연준, 언급만). 인용문은 원문에서 그대로 잘라 대조한다
        의사록(read_minutes): 성명과 같은 방식에 달러 · 국채 금리 항목을 더한다. 주장의 날짜는 회의일이 아니라 의사록 발표일

fetch(url) -> bytes, llm(prompt) -> str (테스트는 가짜를 넘긴다).
"""

import csv
import io
import re
from datetime import date, datetime, timedelta
from decimal import Decimal

from onto.extract import _json, html_to_text, verify_quote

START = date(2022, 1, 1)
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={id}&cosd={since}"
# 지난 발표일 전부(FRED 발표 달력은 지난해까지만 보여 준다). rid 10 = 소비자물가, 50 = 고용
RELEASES = "https://alfred.stlouisfed.org/release/downloaddates?rid={rid}&ff=txt"
HISTORY = 24  # since보다 이만큼(달) 앞에서부터 받는다: 전년 대비 계산과 '평소 움직임' 기준용
FOMC_CALENDAR = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
FOMC_URL = "https://www.federalreserve.gov/newsevents/pressreleases/monetary{ymd}a.htm"
# 의사록: 회의 3주 뒤 나온다. 일정 페이지의 "HTML <br> (Released November 18, 2026)"에서 주소와 발표일을 읽는다
MINUTES_URL = "https://www.federalreserve.gov/monetarypolicy/fomcminutes{ymd}.htm"
MINUTES_SOURCE = "연준 의사록"
CPI_URL = "https://www.bls.gov/news.release/archives/cpi_{mdy}.htm"
# 연준법 2A조: 연준이 좇아야 할 목표. 마지막 개정일을 '말한 날'로 둔다(조문 끝의 개정 이력: Dec. 27, 2000)
LAW_URL = "https://www.federalreserve.gov/aboutthefed/section2a.htm"
LAW_DAY = date(2000, 12, 27)
LAW_QUOTE = (
    "The Board of Governors of the Federal Reserve System and the Federal Open Market Committee shall maintain long run "
    "growth of the monetary and credit aggregates commensurate with the economy's long run potential to increase "
    "production, so as to promote effectively the goals of maximum employment, stable prices, and moderate long-term "
    "interest rates."
)
LAW_GOALS = ("unrate", "cpi", "y10")  # 최대 고용 · 물가 안정 · 적정 장기 금리
RULE = "rule"  # 코드가 만든 주장의 extracted_by
# 성명 문장에 이 낱말이 나오면 그 지표를 언급한 것(첫 문장 하나만). 2년물 · 달러는 성명이 부르는 낱말이 없어 두지 않는다
MENTIONS = {
    "unrate": re.compile(r"unemployment rate|labor market", re.IGNORECASE),
    "cpi": re.compile(r"\binflation\b", re.IGNORECASE),
    "cpi_energy": re.compile(r"\benergy\b", re.IGNORECASE),
    "brent": re.compile(r"\boil\b", re.IGNORECASE),
    "y10": re.compile(r"long(?:er)?-term interest rates|treasury yields", re.IGNORECASE),
}
_SENTENCE = re.compile(r"(?<=[.:])\s+(?=[A-Z])")  # 콜론에서도 끊는다: "...by a 12 – 0 vote: The Committee decided ..."
_JUNK = re.compile(r"^(?:-->\s*)+")  # 페이지 글에 남는 주석 꼬리

# id: (FRED 이름, 화면 이름, 단위, 원자료를 낸 곳, 월간이면 발표 번호(rid), 전년 대비로 읽는가)
# 월간 값은 발표일에야 알려진다. 전년 대비로 읽는 것은 지수로 저장하고 읽을 때 %로 바꾼다
SERIES = {
    "brent": ("DCOILBRENTEU", "브렌트유", "달러", "EIA", None, False),
    "cpi_energy": ("CPIENGSL", "에너지 물가", "전년 대비 %", "BLS", 10, True),
    "cpi": ("CPIAUCSL", "소비자물가", "전년 대비 %", "BLS", 10, True),
    "policy": ("DFEDTARU", "기준금리 상단", "%", "연준", None, False),
    "y2": ("DGS2", "2년물 국채 금리", "%", "연준 H.15", None, False),
    "y10": ("DGS10", "10년물 국채 금리", "%", "연준 H.15", None, False),
    "dollar": ("DTWEXBGS", "달러 지수", "지수", "연준 H.10", None, False),
    "unrate": ("UNRATE", "실업률", "%", "BLS", 50, False),
    # FRED의 비트코인은 Coinbase 자료라 출처 표기가 조건(copyrighted: citation required)
    "btc": ("CBBTCUSD", "비트코인", "달러", "Coinbase", None, False),
}
YOY = {k for k, v in SERIES.items() if v[5]}
# 지표가 무엇인지(영어). AI가 기사 제목 · 10-K 인용이 이 지표를 직접 말하는지 판정할 때 쓴다(2026-12-07).
# 아래 ITEMS는 연준 문서가 다루는 넓은 주제라(energy prices) 지표 하나를 가리키기엔 넓다
MEANING = {
    "brent": "the price of Brent crude oil",
    "cpi_energy": "U.S. consumer energy prices (the energy part of the consumer price index)",
    "cpi": "U.S. consumer price inflation (the consumer price index)",
    "policy": "U.S. interest rates set or moved by the Federal Reserve (the federal funds rate)",
    "y2": "the 2-year U.S. Treasury yield",
    "y10": "the 10-year U.S. Treasury yield",
    "dollar": "the U.S. dollar's exchange value against other currencies",
    "unrate": "the U.S. unemployment rate (the jobs report)",
    "btc": "the price of bitcoin",
}

_RELEASE_DAY = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*$", re.MULTILINE)
_STATEMENT = re.compile(r"pressreleases/monetary(\d{8})a\.htm")
_YEAR_HEAD = re.compile(r">(\d{4}) FOMC Meetings</a></h4>")
_MEETING = re.compile(
    r"fomc-meeting__month[^>]*>\s*<strong>([A-Za-z/]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<", re.DOTALL
)
_MONTHS = {
    m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)
}
_MINUTES = re.compile(r'fomcminutes(\d{8})\.htm">HTML</a>\s*<br>\s*\(Released ([A-Z][a-z]+ \d{1,2}, \d{4})\)')
_DECISION = re.compile(
    r"decided to (maintain|keep|raise|lower) the target range for the federal funds rate"
    r"(?: by [\d/‑-]+ percentage points?)? (?:at|to) ([\d/‑-]+) to ([\d/‑-]+) percent"
)
_ACTION = {"maintain": "동결", "keep": "동결", "raise": "인상", "lower": "인하"}

ITEMS = {
    "decision": "the policy decision announced in this statement",
    "cpi": "consumer price inflation in the United States",
    "cpi_energy": "energy prices",
    "brent": "crude oil prices",
    "unrate": "unemployment and labor market conditions",
}
# 의사록은 금융시장 쪽(달러 · 국채 금리)도 다룬다
MINUTES_ITEMS = {
    **ITEMS,
    "decision": "the policy decision made at this meeting",
    "dollar": "the foreign exchange value of the U.S. dollar",
    "y2": "2-year Treasury yields",
    "y10": "10-year and other longer-term Treasury yields",
}
# 문서 종류: (프롬프트 첫 줄의 문서, 둘째 줄의 낱말, 항목). 성명 쪽은 의사록 전과 같은 프롬프트가 나온다
DOCS = {
    "statement": ("an official Federal Reserve statement", "statement", ITEMS),
    "minutes": ("the official minutes of a Federal Open Market Committee meeting", "minutes", MINUTES_ITEMS),
}

PROMPT = """Below is {doc} dated {day}.
List the links that the {noun} itself makes between the items below.

Items (use these ids only, never invent one):
{items}
Reply with JSON only, no other text:
{{"claims": [{{"from": id, "to": id, "strength": 1 | 2 | 3, "quote": str}}]}}

Rules:
- strength 3: the text says `from` is the direct or main reason for `to`.
- strength 2: the text says `from` is one of several reasons for `to`, or contributed in part.
- strength 1: the text names `from` as relevant to `to` but states no effect (for example, says its implications are uncertain).
- Only links the text states. Do not infer a link from general knowledge.
- quote: a contiguous passage of at most 300 characters copied EXACTLY from the text that states the link.
- If the text states no such link, reply {{"claims": []}}.

Text:
{text}
"""


def parse_csv(body: bytes) -> list[tuple[date, Decimal]]:
    """FRED CSV('observation_date,ID' 머리줄) → [(날짜, 값)]. 값이 비었거나 '.'인 날은 뺀다."""
    rows = list(csv.reader(io.StringIO(body.decode("utf-8"))))[1:]
    return [(date.fromisoformat(d), Decimal(v)) for d, v in rows if v not in ("", ".")]


def parse_release_days(text: str) -> list[date]:
    """ALFRED 발표일 목록(한 줄에 날짜 하나) → 발표일들"""
    return sorted({date.fromisoformat(s) for s in _RELEASE_DAY.findall(text)})


def parse_upcoming(page: str, today: date) -> list[date]:
    """일정 페이지 → today 이후의 회의 결정일(회의 마지막 날). "Jan/Feb · 31-1"처럼 달을 넘으면 뒤쪽 달.
    "22 (notation vote)" 같은 표결만 · 임시 회의처럼 날짜 칸에 글자가 있는 줄은 뺀다."""
    heads = list(_YEAR_HEAD.finditer(page))
    out = set()
    for i, h in enumerate(heads):
        body = page[h.end() : heads[i + 1].start() if i + 1 < len(heads) else len(page)]
        for month, days in _MEETING.findall(body):
            days = days.strip().rstrip("*")
            name = month.split("/")[-1][:3].title()
            if not re.fullmatch(r"\d{1,2}(-\d{1,2})?", days) or name not in _MONTHS:
                continue
            d = date(int(h.group(1)), _MONTHS[name], int(days.split("-")[-1]))
            if d >= today:
                out.add(d)
    return sorted(out)


def parse_minutes(page: str) -> dict[date, tuple[str, date]]:
    """일정 페이지 → {회의일: (의사록 주소, 발표일)}. 발표일이 안 적힌 의사록은 뺀다(날짜를 짐작하지 않는다)."""
    return {
        datetime.strptime(ymd, "%Y%m%d").date(): (
            MINUTES_URL.format(ymd=ymd),
            datetime.strptime(day, "%B %d, %Y").date(),
        )
        for ymd, day in _MINUTES.findall(page)
    }


def _frac(s: str) -> Decimal:
    """'3-3/4' → 3.75, '1/4' → 0.25, '4' → 4 (연준은 줄 안 바뀌는 하이픈 U+2011도 쓴다)"""
    whole, _, part = s.replace("‑", "-").rpartition("-")
    if "/" not in part:
        return Decimal(part)
    a, b = part.split("/")
    return Decimal(whole or 0) + Decimal(a) / Decimal(b)


def parse_decision(text: str) -> tuple[str, Decimal, Decimal] | None:
    """성명문 → ('동결' | '인상' | '인하', 하단, 상단). 못 읽으면 None."""
    m = _DECISION.search(text)
    return (_ACTION[m.group(1)], _frac(m.group(2)), _frac(m.group(3))) if m else None


def _statement_body(text: str) -> str:
    """페이지 글에서 성명 본문만(메뉴 · 바닥글을 AI에 보내지 않는다). 못 찾으면 앞부분."""
    a = text.find("Share ")
    b = min((i for i in (text.find("For media inquiries"), text.find("Voting for")) if i > 0), default=-1)
    return text[a + 6 : b] if 0 <= a < b else text[:6000]


def _minutes_body(text: str) -> str:
    """의사록 페이지 글에서 본문만: 제목부터 표결 앞까지(참석자 명단 · 메뉴 · 바닥글 빼고). 못 찾으면 앞부분."""
    a = text.find("Minutes of the Federal Open Market Committee")
    b = text.find("Voting for", a)
    return text[a:b] if 0 <= a < b else text[:40000]


def extract_claims(
    text: str, day: date, allowed: dict[str, str], llm, kind: str = "statement"
) -> tuple[list[dict], list[dict]]:
    """(통과, 거절). allowed: {id: 설명} 중 지표 · decision 말고 더 쓸 수 있는 사건들. kind: DOCS의 문서 종류.
    통과한 것: {"from", "to", "strength"(1~3), "kind"(strength 1이면 mention, 아니면 cause), "quote"}.
    거절 이유: unknown_id(없는 점) · same_ends · bad_strength · too_long(300자 넘는 인용) · quote_not_found(인용문이 원문에 없음)."""
    doc, noun, items = DOCS[kind]
    ids = {*items, *allowed}
    listed = "".join(f"- {k}: {v}\n" for k, v in {**items, **allowed}.items())
    body = _minutes_body(text) if kind == "minutes" else _statement_body(text)
    answer = llm(PROMPT.format(doc=doc, noun=noun, day=day, items=listed, text=body))
    kept, rejected = [], []
    for c in _json(answer).get("claims", []):
        c = {"from": c.get("from"), "to": c.get("to"), "strength": c.get("strength"), "quote": c.get("quote") or ""}
        c["kind"] = "mention" if c["strength"] == 1 else "cause"
        if c["from"] not in ids or c["to"] not in ids:
            rejected.append({**c, "reason": "unknown_id"})
        elif c["from"] == c["to"]:
            rejected.append({**c, "reason": "same_ends"})
        elif c["strength"] not in (1, 2, 3):
            rejected.append({**c, "reason": "bad_strength"})
        elif len(c["quote"]) > 300:
            rejected.append({**c, "reason": "too_long"})
        elif not verify_quote(c["quote"], text):
            rejected.append({**c, "reason": "quote_not_found"})
        else:
            kept.append(c)
    return kept, rejected


def rule_claims(text: str) -> list[dict]:
    """성명 글 → 코드가 찾은 주장: 결정 문장(decision → policy, 세기 3)과 지표 이름이 나온 첫 문장(지표 → decision, 세기 1).
    {"from", "to", "strength", "quote"}. 인용문은 성명 본문의 한 문장 그대로(300자 넘는 문장은 버린다)."""
    sentences = [_JUNK.sub("", x.strip()) for x in _SENTENCE.split(_statement_body(text))]
    sentences = [x for x in sentences if 0 < len(x) <= 300]
    out = []
    decision = next((x for x in sentences if _DECISION.search(x)), None)
    if decision:
        out.append({"from": "decision", "to": "policy", "strength": 3, "quote": decision})
    for sid, word in MENTIONS.items():
        said = next((x for x in sentences if word.search(x)), None)
        if said:
            out.append({"from": sid, "to": "decision", "strength": 1, "quote": said})
    return [c for c in out if verify_quote(c["quote"], text)]


def _end(conn, ref: str, this: int | None = None) -> tuple[int | None, str | None]:
    """점 이름 → (사건 id, 지표 id) 중 하나. 'decision'은 지금 읽는 성명의 사건."""
    if ref == "decision" and this is not None:
        return this, None
    if conn.execute("SELECT 1 FROM series WHERE id = %s", (ref,)).fetchone():
        return None, ref
    e = conn.execute("SELECT id FROM event WHERE key = %s", (ref,)).fetchone()
    if not e:
        raise ValueError(f"없는 점: {ref}")
    return e["id"], None


def _add_claim(conn, a, b, strength, stated, quote, verified, source, url, by=None) -> int:
    """strength 1은 언급만(mention), 2 · 3은 원인(cause)."""
    return conn.execute(
        "INSERT INTO claim (from_event, from_series, to_event, to_series, kind, strength, stated, quote, verified, "
        "source, url, extracted_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (*a, *b, "mention" if strength == 1 else "cause", strength, stated, quote, verified, source, url, by),
    ).rowcount


def _add_event(conn, key, kind, happened, known, title, source, url, series_id=None) -> int:
    return conn.execute(
        "INSERT INTO event (key, kind, happened, known, title, source, url, series_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (key) DO UPDATE "
        "SET happened = EXCLUDED.happened, known = EXCLUDED.known, title = EXCLUDED.title, url = EXCLUDED.url "
        "WHERE (event.happened, event.known, event.title, event.url) "
        "IS DISTINCT FROM (EXCLUDED.happened, EXCLUDED.known, EXCLUDED.title, EXCLUDED.url)",
        (key, kind, happened, known, title, source, url, series_id),
    ).rowcount


def _pct(new: Decimal, old: Decimal) -> Decimal:
    return ((new / old - 1) * 100).quantize(Decimal("0.1"))


def cpi_title(period: date, value: Decimal, prev: Decimal | None, year_ago: Decimal | None) -> str:
    """물가 발표 사건의 제목. 전월 · 1년 전 값이 없으면 그 비교는 빼고 없다고 적는다(지어내지 않는다)."""
    said = [
        f"{name} 대비 {_pct(value, old):+}%" for name, old in (("전월", prev), ("전년", year_ago)) if old is not None
    ]
    gone = [name for name, old in (("전월", prev), ("1년 전", year_ago)) if old is None]
    head = f"{period.month}월 소비자물가" + (": " + ", ".join(said) if said else " 발표")
    return head + (f" ({' · '.join(gone)} 값이 없음)" if gone else "")


def _months_back(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    return date(y, m + 1, 1)


def sync(conn, fetch, llm, today: date, since: date = START, reread: bool = False) -> dict:
    """지표 값 · 물가 발표 · 연준 성명을 받아 넣고, 아직 안 읽은 성명에서 주장을 뽑는다. 두 번 돌려도 줄이 늘지 않는다.
    llm이 None이면 주장 뽑기는 건너뛴다. reread면 읽은 성명도 다시 읽어 그 성명의 주장을 갈아 끼운다.
    코드가 만드는 주장(연준법 · 결정 · 언급)은 AI 없이도 넣는다. AI가 같은 두 점을 이미 이었으면 AI 쪽을 남긴다.
    돌려주는 값: {"observations", "events", "claims", "rejected", "rules"} 새로 들어간 수(rules: 코드가 만든 주장)."""
    n = dict.fromkeys(("observations", "events", "claims", "rejected", "rules"), 0)
    start = _months_back(since, HISTORY)

    # 1. 발표일: 월간 값의 '알려진 날'(3월 물가 → 4월 10일)
    releases: dict[int, list[date]] = {}
    for rid in sorted({v[4] for v in SERIES.values() if v[4]}):
        releases[rid] = parse_release_days(fetch(RELEASES.format(rid=rid)).decode("utf-8", "replace"))
        if not releases[rid] or releases[rid][0] > since:
            raise ValueError(f"발표일(rid {rid})이 {since}부터 있지 않다(ALFRED 발표일 목록 모양이 바뀌었을 수 있다)")

    def released(rid: int, period: date) -> date | None:
        """그달 값이 나온 날: 뒤에 오는 첫 발표 달의 마지막 발표일(같은 달에 가중치 개정 같은 다른 발표가 앞서 있기도 하다)"""
        later = [d for d in releases[rid] if (d.year, d.month) > (period.year, period.month)]
        return max((d for d in later if (d.year, d.month) == (later[0].year, later[0].month)), default=None)

    # 2. 지표 값
    for sid, (fred, name, unit, source, rid, _yoy) in SERIES.items():
        conn.execute(
            "INSERT INTO series (id, name, unit, source, url) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
            (sid, name, unit, source, f"https://fred.stlouisfed.org/series/{fred}"),
        )
        for period, value in parse_csv(fetch(FRED_CSV.format(id=fred, since=start))):
            known = (released(rid, period) or period + timedelta(days=45)) if rid else period
            n["observations"] += conn.execute(
                "INSERT INTO observation (series_id, period, value, known) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (series_id, period) DO UPDATE SET value = EXCLUDED.value, known = EXCLUDED.known "
                "WHERE (observation.value, observation.known) IS DISTINCT FROM (EXCLUDED.value, EXCLUDED.known)",
                (sid, period, value, known),
            ).rowcount

    # 3. 물가 발표를 사건으로: 제목에 그달 숫자를 적는다(비교할 달 값이 없으면 그 비교만 뺀다. 예: 2025-10은 셧다운으로 없음)
    cpi = {r["period"]: r for r in conn.execute("SELECT period, value, known FROM observation WHERE series_id = 'cpi'")}
    for period, row in cpi.items():
        if period < since:
            continue
        prev, year_ago = cpi.get(_months_back(period, 1)), cpi.get(_months_back(period, 12))
        title = cpi_title(period, row["value"], prev and prev["value"], year_ago and year_ago["value"])
        url = CPI_URL.format(mdy=row["known"].strftime("%m%d%Y"))
        n["events"] += _add_event(
            conn, f"cpi-{period:%Y-%m}", "cpi", row["known"], row["known"], title, "BLS", url, "cpi"
        )

    # 4. 연준 성명: 일정 페이지에 HTML 성명이 걸린 회의만. 금리 결정 문장이 없는 발표(예: 2025-08-22 장기 목표 · 전략 개정)는
    #    회의 결정이 아니라 넣지 않는다(넣지 않았으니 다음 날 다시 받아 보지만 한 쪽뿐이다)
    have = {r["key"]: r for r in conn.execute("SELECT id, key, url, happened, read_at FROM event WHERE kind = 'fomc'")}
    pages: dict[str, str] = {}
    calendar = fetch(FOMC_CALENDAR).decode("utf-8", "replace")
    for day in parse_upcoming(
        calendar, today
    ):  # 앞으로의 결정일(내 종목 한 장의 '다음 FOMC'). 지난 사실이 아니라 event에 넣지 않는다
        conn.execute(
            "INSERT INTO upcoming (kind, day, title, url) VALUES ('fomc', %s, 'FOMC 결정', %s) ON CONFLICT DO NOTHING",
            (day, FOMC_CALENDAR),
        )
    for ymd in sorted(set(_STATEMENT.findall(calendar))):
        day = datetime.strptime(ymd, "%Y%m%d").date()
        key = f"fomc-{day}"
        if day < since or key in have:
            continue
        url = FOMC_URL.format(ymd=ymd)
        text = html_to_text(fetch(url).decode("utf-8", "replace"))
        if not (d := parse_decision(text)):
            continue
        pages[url] = text
        title = f"연준: {d[0]} ({d[1]:.2f}~{d[2]:.2f}%)"
        n["events"] += _add_event(conn, key, "fomc", day, day, title, "연준", url, "policy")
    # 5. 아직 안 읽은 성명에서 주장 뽑기. 그날까지 알려진 최근 반년의 손으로 넣은 사건만 이을 수 있다
    if llm is not None:
        _read_statements(conn, fetch, llm, today, since, reread, pages, n)

    # 6. 코드가 만드는 주장. AI 뒤에 넣는다: 같은 두 점은 AI가 원인으로 뽑은 쪽이 남게(ON CONFLICT DO NOTHING).
    #    이미 코드 주장이 있는 문서는 다시 받지 않는다(다시 읽기로 지워졌으면 다시 넣는다)
    done = {r["url"] for r in conn.execute("SELECT DISTINCT url FROM claim WHERE extracted_by = %s", (RULE,))}
    for ev in conn.execute("SELECT id, url, happened FROM event WHERE kind = 'fomc' ORDER BY happened").fetchall():
        if ev["url"] in done:
            continue
        text = pages.get(ev["url"]) or html_to_text(fetch(ev["url"]).decode("utf-8", "replace"))
        for c in rule_claims(text):
            n["rules"] += _add_claim(
                conn, _end(conn, c["from"], ev["id"]), _end(conn, c["to"], ev["id"]), c["strength"], ev["happened"],
                c["quote"], True, "연준", ev["url"], RULE,
            )  # fmt: skip
    if LAW_URL not in done and verify_quote(LAW_QUOTE, html_to_text(fetch(LAW_URL).decode("utf-8", "replace"))):
        _add_event(conn, "law-2a", "law", LAW_DAY, LAW_DAY, "연준법 2A조: 통화정책 목표", "연준법", LAW_URL)
        law = conn.execute("SELECT id FROM event WHERE key = 'law-2a'").fetchone()["id"]
        for sid in LAW_GOALS:
            n["rules"] += _add_claim(
                conn, (None, sid), (law, None), 2, LAW_DAY, LAW_QUOTE, True, "연준법", LAW_URL, RULE
            )
    return n


def _read_statements(conn, fetch, llm, today: date, since: date, reread: bool, pages: dict, n: dict) -> None:
    """아직 안 읽은 성명(reread면 since 뒤 전부)에서 AI로 주장을 뽑아 n에 센다."""
    if reread:
        conn.execute("UPDATE event SET read_at = NULL WHERE kind = 'fomc' AND happened >= %s", (since,))
    todo = conn.execute("SELECT id, url, happened FROM event WHERE kind = 'fomc' AND read_at IS NULL ORDER BY happened")
    for ev in todo.fetchall():
        text = pages.get(ev["url"]) or html_to_text(fetch(ev["url"]).decode("utf-8", "replace"))
        near = conn.execute(
            "SELECT key, title, happened FROM event WHERE kind = 'news' AND known <= %s AND happened >= %s",
            (ev["happened"], ev["happened"] - timedelta(days=180)),
        ).fetchall()
        allowed = {r["key"]: f"{r['title']} ({r['happened']})" for r in near}
        kept, bad = extract_claims(text, ev["happened"], allowed, llm)
        n["rejected"] += len(bad)
        conn.execute(
            "DELETE FROM claim WHERE url = %s AND verified", (ev["url"],)
        )  # 다시 읽을 때: 이 성명의 옛 주장을 갈아 끼운다
        for c in kept:
            n["claims"] += _add_claim(
                conn, _end(conn, c["from"], ev["id"]), _end(conn, c["to"], ev["id"]), c["strength"], ev["happened"],
                c["quote"], True, "연준", ev["url"], getattr(llm, "model", None),
            )  # fmt: skip
        conn.execute("UPDATE event SET read_at = %s WHERE id = %s", (today, ev["id"]))


def read_minutes(conn, fetch, llm, today: date, since: date = START) -> dict:
    """성명을 넣어 둔 회의 중 의사록이 나왔고 아직 안 읽은 것에서 AI로 주장을 뽑는다. 한 번 읽은 의사록은 다시 읽지 않는다(0건이어도).
    주장의 날짜는 의사록 발표일, 출처는 의사록 주소. decision은 그 회의의 사건. 의사록마다 커밋한다(중간에 멈춰도 읽은 것은 남게).
    돌려주는 값: {"minutes", "claims", "rejected"} 읽은 의사록 · 들어간 주장 · 버린 주장."""
    n = dict.fromkeys(("minutes", "claims", "rejected"), 0)
    listing = parse_minutes(fetch(FOMC_CALENDAR).decode("utf-8", "replace"))
    todo = conn.execute(
        "SELECT id, happened FROM event WHERE kind = 'fomc' AND minutes_read IS NULL AND happened >= %s ORDER BY happened",
        (since,),
    ).fetchall()
    for ev in [e for e in todo if e["happened"] in listing]:
        url, released = listing[ev["happened"]]
        text = html_to_text(fetch(url).decode("utf-8", "replace"))
        near = conn.execute(
            "SELECT key, title, happened FROM event WHERE kind = 'news' AND known <= %s AND happened >= %s",
            (released, released - timedelta(days=180)),
        ).fetchall()
        allowed = {r["key"]: f"{r['title']} ({r['happened']})" for r in near}
        kept, bad = extract_claims(text, ev["happened"], allowed, llm, "minutes")
        n["rejected"] += len(bad)
        for c in kept:
            n["claims"] += _add_claim(
                conn, _end(conn, c["from"], ev["id"]), _end(conn, c["to"], ev["id"]), c["strength"], released,
                c["quote"], True, MINUTES_SOURCE, url, getattr(llm, "model", None),
            )  # fmt: skip
        conn.execute("UPDATE event SET minutes_read = %s WHERE id = %s", (today, ev["id"]))
        conn.commit()
        n["minutes"] += 1
    return n


def add_event(conn, title: str, happened: date, url: str, source: str, known: date | None = None) -> str:
    """손으로 넣는 사건(제목 + 링크만). 돌려주는 값: 사건 이름(예: news-2026-03-01-1), 주장을 이을 때 쓴다."""
    if not title.strip() or not source.strip() or not url.startswith(("http://", "https://")):
        raise ValueError("제목 · 출처 이름 · http(s) 링크가 모두 있어야 한다")
    known = known or happened
    if known < happened:
        raise ValueError("알려진 날이 일어난 날보다 앞설 수 없다")
    same_day = conn.execute("SELECT count(*) AS n FROM event WHERE kind = 'news' AND happened = %s", (happened,))
    key = f"news-{happened}-{same_day.fetchone()['n'] + 1}"
    _add_event(conn, key, "news", happened, known, title.strip(), source.strip(), url)
    return key


def add_claim(
    conn, from_: str, to: str, url: str, source: str, stated: date, strength: int = 2, quote: str | None = None
) -> bool:
    """손으로 넣는 주장: 출처가 "from → to"라고 말했다. 양 끝은 지표 id(brent 등)나 사건 이름. 원문 대조는 하지 않는다(verified=False).
    strength: 3 직접 원인 · 2 여러 원인 중 하나 · 1 언급만. 이미 같은 출처의 같은 주장이 있으면 False."""
    if strength not in (1, 2, 3):
        raise ValueError("strength는 1 · 2 · 3 중 하나")
    if not source.strip() or not url.startswith(("http://", "https://")):
        raise ValueError("출처 이름과 http(s) 링크가 있어야 한다")
    a, b = _end(conn, from_), _end(conn, to)
    if a == b:
        raise ValueError("양 끝이 같은 점이다")
    return bool(_add_claim(conn, a, b, strength, stated, quote or None, False, source.strip(), url))


def read(conn, asof: date | None = None, since: date = START) -> dict:
    """asof(기본: 전부)까지 알려진 지표 값 · 사건 · 주장. 양 끝 중 하나라도 아직 안 알려진 주장은 빠진다.
    지표 점은 [알려진 날, 값]. 월간 지표는 전년 대비 %(1년 전 값이 있어야 나온다)."""
    asof = asof or date.max
    series = []
    for s in conn.execute("SELECT id, name, unit, source, url FROM series ORDER BY id").fetchall():
        rows = conn.execute(
            "SELECT period, value, known FROM observation WHERE series_id = %s AND known <= %s ORDER BY period",
            (s["id"], asof),
        ).fetchall()
        if s["id"] in YOY:
            by = {r["period"]: r["value"] for r in rows}
            points = [
                [r["known"], _pct(r["value"], by[_months_back(r["period"], 12)])]
                for r in rows
                if r["period"] >= since and _months_back(r["period"], 12) in by
            ]
        else:
            points = [[r["known"], r["value"]] for r in rows if r["period"] >= since]
        series.append({**s, "points": points})
    events = conn.execute(
        "SELECT key, kind, happened, known, title, source, url, series_id AS series, quote, via FROM event "
        "WHERE known <= %s AND happened >= %s ORDER BY happened, key",
        (asof, since),
    ).fetchall()
    claims = conn.execute(
        "SELECT c.id, coalesce('event:' || fe.key, 'series:' || c.from_series) AS \"from\", "
        "coalesce('event:' || te.key, 'series:' || c.to_series) AS \"to\", "
        "c.kind, c.strength, c.stated, c.quote, c.verified, c.source, c.url, c.extracted_by AS by "
        "FROM claim c LEFT JOIN event fe ON fe.id = c.from_event LEFT JOIN event te ON te.id = c.to_event "
        "WHERE c.stated <= %(a)s AND c.stated >= %(s)s AND coalesce(fe.known, c.stated) <= %(a)s "
        "AND coalesce(te.known, c.stated) <= %(a)s AND coalesce(fe.happened, c.stated) >= %(s)s "
        "AND coalesce(te.happened, c.stated) >= %(s)s ORDER BY c.stated, c.id",
        {"a": asof, "s": since},
    ).fetchall()
    return {"series": series, "events": events, "claims": claims}

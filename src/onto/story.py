"""이야기 노드: 일반 뉴스 제목에서 평소보다 튄 낱말을 스스로 찾아 노드로 만들고, 지표처럼 계속 따라간다.

  받기    GDELT 기사 목록(GAL) 하루치에서 영어 · 경제 매체(OUTLETS) 제목만. 본문은 받지도 저장하지도 않는다(제목 한 줄 + 링크)
  세기    제목의 한 낱말 · 두 낱말 묶음마다 그날 몇 건인지. 5건 이상만 term_day에 적는다
  찾기    10건 이상 · 직전 9일 최대의 2.5배 · 매체 3곳 이상 · 한 매체가 절반 이하인 낱말. 낱말 · 회사 목록은 없다(회사 이름도 낱말이다)
  묶기    같은 제목을 30% 이상 공유하는 낱말은 한 묶음. 제목이 조금 겹치는 두 묶음은 AI에게 같은 이야기인지 묻는다.
          제목의 절반 넘게가 종합 매체(GENERAL) 것인 묶음은 버린다(배우 별세 · 다른 나라 선거: 경제 매체는 거의 다루지 않은 일).
          매체 수로는 못 거른다(michael 같은 낱말은 경제 매체의 다른 기사에도 있다). 2026-12-05에 25일치로 견줌
  거르기  묶음의 제목들이 한 사건이 아니면(play · earnings처럼 낱말만 같은 무관한 기사) 버린다. judge에게 묻는다
  이어 가기  살아 있는 이야기의 대표 낱말이 다시 튀면 AI에게 후속인지 묻고, 예면 한 줄을 붙인다. 아니오면 옛 이야기를 닫고 새 이야기를 연다.
          다시 튀지 않아도 이야기 낱말 2개 이상이 든 제목이 MIN_N건 이상이면 같은 이야기에 새 사실이 있는지 묻고, 예면 줄을 붙인다
          (12-04 비트코인 · 양자 이야기: 대표 낱말 encryption은 33 → 14건으로 줄었지만 bitcoin · quantum 제목이 이어졌다).
          새 묶음이 살아 있는 이야기와 낱말 조각을 공유하거나(anthropic ipo 와 anthropic · ipo) 묶음 제목의 30% 이상에 그 이야기의
          낱말이 있을 때도(전날 midterm elections 이야기와 오늘 democrats 묶음) 후속인지 묻고, 예면 그 이야기에 붙인다
  이야기  남은 묶음은 새 이야기(하루 MAX_NEW개, 제목 많은 순). 생기기 전의 평소(base)를 고정해 둔다
  줄      하루 한 줄: 우리말 한 줄 + 대표 제목 + 서로 다른 사실을 말하는 제목 최대 MORE개(제목 · 매체 · 링크만). 줄의 제목 중
          지표 값 · 움직임이나 연준의 결정 · 발언을 직접 말하는 것을 AI가 고른다(tied: 그래프의 이야기 → 지표 · 연준 선, 인용 = 그 제목)
  사라짐  마지막 줄이 붙은 날부터 FADE_DAYS일이 지나면 그래프에서 빠진다(DB에는 남는다). 낱말 건수로 재면 concerns처럼
          늘 흔한 낱말을 대표로 둔 이야기가 사라지지 않는다
  15분마다(sync_now, 2026-12-07)  오늘(UTC) 새로 올라온 분 파일만 받아 쌓고(collect), 오늘 지금까지의 제목을 위 규칙 그대로 센다.
          기준을 넘으면 그때 이야기를 열고 · 잇는다. 오늘 건수는 잠정(partial). UTC 자정 + CLOSE_AFTER가 지난 첫 실행이 그날 전체를
          다시 받아 확정 건수를 적고(마감), 그날 줄을 하루 전체 제목으로 다시 쓴다. 같은 질문은 하루 한 번(story_ask),
          하루 상한(MAX_NEW · MAX_ASK)은 그날 모든 실행의 합. 평소(base)는 마감한 날로만 잰다

AI가 하는 일: 두 제목 묶음이 같은 이야기(의 후속)인지 · 새 사실이 있는지 예/아니오, 제목들이 한 사건인지 예/아니오,
제목들을 우리말 한 줄로 옮기고 다른 사실을 말하는 제목 고르기, 줄의 제목이 직접 말하는 지표 고르기.
무엇이 중요한지 · 크기는 건수가 정한다. 한 줄은 llm(Haiku), 예/아니오 · 지표 고르기는 judge(Sonnet)가 한다.
2026-12-04에 21일치로 견준 결과: 한 사건인지는 Haiku가 코어위브 · IMF를 버렸고(89/111, Sonnet 111/111),
같은 이야기인지는 Haiku가 같은 날의 암호화 · 양자 묶음과 중간선거 묶음을 갈랐다(0.2, Sonnet 0.85 이상).
read(day) -> [(매체, 제목, 주소)], llm(prompt) · judge(prompt) -> str (테스트는 가짜를 넘긴다).
"""

import gzip
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta

import requests
from psycopg.types.json import Jsonb

from onto.flow import MEANING

START = date(2026, 9, 1)
SOURCE, SOURCE_URL = "GDELT", "https://www.gdeltproject.org/"
GAL = "https://data.gdeltproject.org/gdeltv3/gal/{stamp}.gal.json.gz"
USER_AGENT = "onto-story-sync/0.2 (reads new article list files every 15 minutes)"
LATE = timedelta(minutes=30)  # 없던(404) 분 파일을 이만큼 동안은 다음 실행이 다시 본다(조금 늦게 올라오는 파일)
CLOSE_AFTER = timedelta(
    minutes=20
)  # UTC 자정에서 이만큼 지난 첫 실행이 어제를 마감한다(그 전에는 오늘 것도 세지 않는다)

PEAK_DAYS = 7  # 화면이 이야기를 줄 세울 때 보는 기간: 이 안에서 가장 크게 튄 날
STORE_MIN = 5  # 이 건수부터 term_day에 적는다. 적히지 않은 날은 STORE_MIN - 1건으로 본다
MIN_N = 10  # 후보가 되는 최소 건수
SPIKE, ATTACH = 2.5, 2.0  # 직전 BASE_DAYS일 최대 대비: 이야기를 여는 배수, 묶음에 붙는 배수
BASE_DAYS, MIN_BASE_DAYS = 9, 5  # 평소를 재는 날 수, 이만큼 쌓이기 전에는 세기만 한다
MIN_OUTLETS, MAX_SHARE = 3, 0.5  # 매체 수, 한 매체가 차지해도 되는 몫(틀 문구를 거른다)
MAX_GENERAL = 0.5  # 묶음의 제목 중 종합 매체 것이 차지해도 되는 몫
OVERLAP = 0.3  # 두 낱말이 이만큼 같은 제목에 나오면 한 묶음
MAX_NEW, MAX_ASK = 5, 10  # 하루에 새로 여는 이야기 수, 묶음끼리 같은지 AI에게 묻는 횟수
RESPIKE, RESPIKE_DAYS = 1.5, 3  # 살아 있는 이야기가 다시 튄 날: 직전 3일 최대의 1.5배
KEEP, FADE_DAYS = 1.5, 30  # 다시 튀었다고 보려면 고정된 평소의 이 배수 이상, 마지막 줄에서 이만큼(날) 지나면 사라진다
NOT_COMPANY = {"nasdaq", "nyse", "news"}  # 상장사 이름이지만 제목에서는 거의 다른 뜻으로 쓰인다("NASDAQ:CRWV", "news")
WITH = 0.5  # 이야기의 그날 제목 가운데 이만큼에 이름이 나온 상장사도 그 이야기의 회사다(늘 기사가 많아 이름 자체는 튀지 않는 큰 회사: nvidia)
LOWER = 0.2  # 제목에서 소문자로 이만큼 쓰이는 낱말은 회사 이름으로 보지 않는다(apple · target 같은 보통 낱말)
CANDIDATES, MORE = 12, 2  # 한 줄을 쓸 때 AI에게 보이는 제목 수, 대표 말고 더 고르는 제목 수
RECHECK_DAYS = 14  # 한 번 다시 보기(recheck)가 거슬러 보는 날
# 줄의 제목이 직접 말하는지 AI가 고르는 그래프의 점: 지표 전부와 연준(점 하나)
TIES = {
    **{"series:" + k: v for k, v in MEANING.items()},
    "fed": "the Federal Reserve: its rate decision, statement, or officials' remarks on monetary policy",
}


def _set(words: str) -> frozenset:
    return frozenset(words.split())


OUTLETS = _set(
    "cnbc.com reuters.com bloomberg.com wsj.com ft.com marketwatch.com barrons.com investors.com seekingalpha.com "
    "fool.com finance.yahoo.com benzinga.com 247wallst.com businessinsider.com fortune.com forbes.com axios.com "
    "nytimes.com apnews.com theinformation.com siliconangle.com techcrunch.com theregister.com investing.com "
    "thestreet.com morningstar.com economist.com nikkei.com asia.nikkei.com qz.com cnn.com bbc.com bbc.co.uk "
    "theguardian.com washingtonpost.com investinglive.com zerohedge.com datacenterdynamics.com"
)
GENERAL = _set(
    "nytimes.com apnews.com cnn.com bbc.com bbc.co.uk theguardian.com washingtonpost.com axios.com"
)  # 종합 매체
STOP = _set(
    "the a an and or of to in on for with at by from as is are was be it its this that these those his her their our "
    "your my i you he she we they will would could should can may has have had not no but if than then so up out over "
    "after before into about more most new says say said what why how when who which just now here there one two "
    "three s t vs amid"
)
# 날짜 낱말은 주제가 아니다("Stock Market Today, Nov. 19")
CALENDAR = _set(
    "jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june july august september "
    "october november december monday tuesday wednesday thursday friday saturday sunday today"
)
_WORD = re.compile(r"[A-Za-z][A-Za-z'&-]+")
# pbc: 공익법인("Anthropic, PBC"). 빠져 있어 이름이 "anthropic pbc"가 되고 제목의 Anthropic에 ANT가 안 붙었다
_SUFFIX = _set(
    "inc corp corporation co company ltd plc holdings holding group the sa nv ag se lp llc trust class com pbc"
)

# "같은 사건인가"로 물으면 상장 서류와 상장, 퇴진과 복귀를 다른 일로 본다(두 모델 모두) → "같은 이야기의 후속인가"로 묻는다
SAME_PROMPT = """Group A is how a news story was reported on {da}. Group B is headlines from {db}.
Is Group B the SAME ongoing story as Group A, or a later development of it: the same company or subject AND the same affair
(for example a filing and then the listing it led to, a resignation and then the reinstatement, a crash and then its aftermath)?
Answer false if they only share a company, a sector or a kind of event (two different companies' earnings, two different elections,
the same company in two unrelated matters).

Group A:
{a}

Group B:
{b}

Reply with JSON only, no other text:
{{"same": true | false, "p": number}}
p is your probability, from 0 to 1, that B is the same story as A or continues it.
"""

ONE_PROMPT = """Below are news headlines from {day} that share the words: {terms}.
Do most of them report ONE specific news story (one event, one company's news, one decision, one incident)?
Answer false if they are unrelated stories that merely share a common word, or the same kind of routine news about many different companies (for example many companies' earnings).

{titles}

Reply with JSON only, no other text:
{{"one": true | false, "p": number}}
p is your probability, from 0 to 1, that they are one story.
"""

# 다시 튀지 않은 날: 같은 이야기라도 어제 기사를 되풀이하는 날에는 줄을 붙이지 않는다
NEW_PROMPT = """Group A is how a news story was reported up to {da}. Group B is headlines from {db} that share its words.
Is Group B the SAME ongoing story as Group A (the same company or subject AND the same affair)?
And does Group B report a NEW fact that Group A does not (a new event, decision, figure or reaction), rather than repeating it?

Group A:
{a}

Group B:
{b}

Reply with JSON only, no other text:
{{"same": true | false, "new": true | false, "p": number}}
p is your probability, from 0 to 1, that B is the same story as A.
"""

# 12-03 비트코인 이야기는 대표 제목 하나만 남아 같은 날의 NSA 경고 · 빅테크 촉구 기사가 빠졌다 → 다른 사실을 말하는 제목을 더 고른다.
# 그래도 12-07 다시 보기에서 후보의 NSA 제목 3개를 두고 논평 · 빅테크만 골랐다 → 이야기를 일으킨 쪽(누가 말하거나 한 일)을 먼저
LINE_PROMPT = """Below are numbered news headlines from {day} about one news story.
Write one plain Korean line of at most 40 characters saying what happened.
Use only what the headlines say. No opinion, no cause the headlines do not state.
Then pick up to {more} other headlines (by number, never 1) that each state a fact headline 1 does not, and differ from each other.
First pick a headline that names who said or did what set off the story (an agency, company, official or report) if headline 1 does not name them.
Do not pick headlines that only repeat headline 1's move or give commentary. Pick none if all of them do.

{titles}

Reply with JSON only, no other text:
{{"title": str, "more": [number]}}
"""

TIE_PROMPT = """Below are numbered news headlines from {day}, and a list of items.
For each item that a headline itself reports on (the item's level or move, or for the Federal Reserve its decision or remarks),
give the item id and the number of the headline that states it most directly.
Leave out an item that a headline only relates to, may affect, or mentions in passing. Most headlines report on none.

Items (use these ids only, never invent one):
{targets}
Headlines:
{titles}

Reply with JSON only, no other text:
{{"ties": [{{"id": str, "headline": number}}]}}
"""


class Gal:
    """진짜 네트워크용 read. Gal()(day) -> 그날의 [(매체, 제목, 주소)].
    GDELT 기사 목록은 분 단위 파일이고 없는 분이 대부분이라(404) 하루 1,440개 주소를 모두 두드린다 → workers개를 나란히."""

    def __init__(self, workers: int = 6):
        self.workers = workers
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT

    def _file(self, stamp: str) -> list[tuple[str, str, str]] | None:
        """그 분의 제목들. 파일이 없으면(404) None."""
        for attempt in range(3):
            try:
                r = self.session.get(GAL.format(stamp=stamp), timeout=60)
            except requests.RequestException:
                continue
            if r.status_code == 404:
                return None
            if r.status_code == 200:
                return parse_gal(r.content)
        raise RuntimeError(f"GDELT 기사 목록을 받지 못함: {stamp}")  # 반쯤 받은 날을 적지 않게 멈춘다

    def __call__(self, day: date) -> list[tuple[str, str, str]]:
        t = datetime(day.year, day.month, day.day)
        stamps = [(t + timedelta(minutes=i)).strftime("%Y%m%d%H%M%S") for i in range(1440)]
        with ThreadPoolExecutor(self.workers) as pool:
            return [row for rows in pool.map(self._file, stamps) if rows for row in rows]

    def minutes(self, at: list[datetime]) -> dict[datetime, list | None]:
        """분마다 제목(없는 분은 None). 세 번 받지 못한 분은 빼고 돌려준다(다음 실행이 다시 받는다)."""

        def one(t: datetime):
            try:
                return t, self._file(t.strftime("%Y%m%d%H%M%S"))
            except RuntimeError:
                return t, False

        with ThreadPoolExecutor(self.workers) as pool:
            return {t: rows for t, rows in pool.map(one, at) if rows is not False}


def parse_gal(body: bytes) -> list[tuple[str, str, str]]:
    """기사 목록 파일(gzip, 한 줄에 JSON 하나) → 영어 · 경제 매체의 (매체, 제목, 주소)."""
    rows = []
    for line in gzip.decompress(body).decode("utf-8", "replace").splitlines():
        try:
            a = json.loads(line)
        except ValueError:
            continue
        domain = (a.get("domain") or "").removeprefix("www.")
        title = " ".join((a.get("title") or "").split())
        if (a.get("lang") or "").lower() in ("en", "english") and domain in OUTLETS and title and a.get("url"):
            rows.append((domain, title, a["url"]))
    return rows


def collect(conn, gal, now: datetime) -> list[tuple[str, str, str]]:
    """오늘(UTC) 0시부터 now까지 아직 받지 않은 분 파일을 받아 쌓고(gal_row), 오늘 쌓인 제목 전부를 분 순서로 돌려준다.
    받은 분은 gal_minute에 적어 다시 받지 않는다. 없던 분(404)은 LATE가 지나야 적는다. 어제보다 오래된 것은 지운다.
    gal.minutes(분들) -> {분: 제목들 또는 None}. 실패한 실행이 받은 것을 잃지 않게 여기서 커밋한다."""
    start = datetime.combine(now.date(), time())
    have = {r["minute"] for r in conn.execute("SELECT minute FROM gal_minute WHERE minute >= %s", (start,))}
    todo = [start + timedelta(minutes=i) for i in range(int((now - start) / timedelta(minutes=1)))]
    for t, rows in sorted(gal.minutes([t for t in todo if t not in have]).items()):
        if rows is None and t > now - LATE:
            continue
        conn.execute("INSERT INTO gal_minute (minute) VALUES (%s)", (t,))
        if rows:
            conn.cursor().executemany(
                "INSERT INTO gal_row (minute, i, domain, title, url) VALUES (%s, %s, %s, %s, %s)",
                [(t, i, *r) for i, r in enumerate(rows)],
            )
    conn.execute("DELETE FROM gal_row WHERE minute < %s", (start - timedelta(days=1),))
    conn.execute("DELETE FROM gal_minute WHERE minute < %s", (start - timedelta(days=1),))
    conn.commit()
    return [
        (r["domain"], r["title"], r["url"])
        for r in conn.execute("SELECT domain, title, url FROM gal_row WHERE minute >= %s ORDER BY minute, i", (start,))
    ]


def company_names(listing: dict) -> dict[str, tuple[int, str]]:
    """SEC company_tickers.json → {이름(소문자, 회사 꼬리말 뗌, 한두 낱말): (cik, 티커)}. 같은 이름은 앞(큰 회사)이 이긴다.
    예: "CoreWeave, Inc." → coreweave, "NVIDIA CORP" → nvidia. 세 낱말 이상인 이름은 맞추지 않는다."""
    names: dict[str, tuple[int, str]] = {}
    for c in listing.values():
        words = [w for w in re.findall(r"[a-z0-9&']+", c["title"].lower()) if w not in _SUFFIX]
        name = " ".join(words)
        if 1 <= len(words) <= 2 and len(name) >= 4 and name not in STOP and name not in NOT_COMPANY:
            names.setdefault(name, (int(c["cik_str"]), c["ticker"]))
    return names


def count(rows: list[tuple[str, str, str]]) -> dict:
    """그날 제목들 → {"titles": [(매체, 제목, 주소)](같은 제목은 한 번), "at": {낱말: 제목 번호들},
    "outlets": {낱말: {매체: 건수}}, "lower": {낱말: 소문자로 쓰인 건수}}."""
    titles, at, outlets, lower, seen = [], defaultdict(set), defaultdict(Counter), Counter(), set()
    for domain, title, url in rows:
        head = title.split(" | ")[0]  # "제목 | 매체 이름"
        if head.lower() in seen:
            continue
        seen.add(head.lower())
        raw = [w[:-2] if w.lower().endswith("'s") else w for w in _WORD.findall(head.replace("’", "'"))]
        words = [w.lower() for w in raw]
        found = {}  # 낱말 → 소문자로 쓰였는가
        for i, w in enumerate(words):
            if w in STOP:
                continue
            if len(w) > 2:
                found[w] = found.get(w, False) or raw[i].islower()
            if i + 1 < len(words) and words[i + 1] not in STOP:
                pair = f"{w} {words[i + 1]}"
                found[pair] = found.get(pair, False) or (raw[i].islower() and raw[i + 1].islower())
        for term, low in found.items():
            at[term].add(len(titles))
            outlets[term][domain] += 1
            lower[term] += low
        titles.append((domain, head, url))
    return {"titles": titles, "at": at, "outlets": outlets, "lower": lower}


def _past(conn, days: list[date], terms: list[str]) -> dict[str, int]:
    """그 날들에 적힌 낱말별 최대 건수. 적히지 않았으면 STORE_MIN - 1(그보다 적었다는 것만 안다)."""
    found = {
        r["term"]: r["n"]
        for r in conn.execute(
            "SELECT term, max(n) AS n FROM term_day WHERE day = ANY(%s) AND term = ANY(%s) GROUP BY term", (days, terms)
        )
    }
    return {t: found.get(t, STORE_MIN - 1) for t in terms}


def clusters(day: dict, base: dict[str, int]) -> list[dict]:
    """튄 낱말을 같은 제목에 함께 나온 것끼리 묶는다. 제목 많은 묶음부터.
    [{"terms": [낱말](건수 많은 순), "lead": 대표 낱말(SPIKE를 넘긴 것 중 건수 최대), "titles": {제목 번호}}]"""
    at, ratio = day["at"], {}
    for term, where in at.items():
        n = len(where)
        if n < MIN_N or set(term.split()) & CALENDAR:
            continue
        by = day["outlets"][term]
        if len(by) >= MIN_OUTLETS and max(by.values()) / n <= MAX_SHARE and n / (base[term] + 1) >= ATTACH:
            ratio[term] = n / (base[term] + 1)
    group = {t: t for t in ratio}

    def root(t: str) -> str:
        while group[t] != t:
            group[t] = group[group[t]]
            t = group[t]
        return t

    terms = sorted(ratio)
    for i, a in enumerate(terms):
        for b in terms[i + 1 :]:
            if len(at[a] & at[b]) / min(len(at[a]), len(at[b])) >= OVERLAP:
                group[root(a)] = root(b)
    found = defaultdict(list)
    for t in terms:
        found[root(t)].append(t)
    out = []
    for members in found.values():
        hot = [t for t in members if ratio[t] >= SPIKE]
        titles = set().union(*(at[t] for t in members))
        if hot and sum(day["titles"][i][0] in GENERAL for i in titles) / len(titles) <= MAX_GENERAL:
            members.sort(key=lambda t: (-len(at[t]), t))
            out.append({"terms": members, "lead": max(hot, key=lambda t: (len(at[t]), t)), "titles": titles})
    return sorted(out, key=lambda c: (-len(c["titles"]), c["lead"]))


def _headlines(day: dict, terms: list[str], titles: set[int], k: int = 5) -> list[tuple[str, str, str]]:
    """묶음의 대표 제목 k개: 묶음의 낱말이 많이 든 제목부터, 되도록 매체가 겹치지 않게."""
    order = sorted(titles, key=lambda i: (-sum(i in day["at"][t] for t in terms), i))
    first, rest, used = [], [], set()
    for i in order:
        domain = day["titles"][i][0]
        (rest if domain in used else first).append(i)
        used.add(domain)
    return [day["titles"][i] for i in (first + rest)[:k]]


def _ask(llm, prompt: str) -> dict:
    """JSON 답을 읽는다. 풀이를 쓰고 답하거나 JSON을 두 개 주기도 해서(2026-11-23치에서 멈춤) 마지막 JSON 하나를 읽는다.
    JSON이 없으면(글로만 답하면) 한 번 더 묻는다."""

    def last(answer: str) -> dict:
        found, i = None, answer.find("{")
        while i >= 0:
            try:
                found, end = json.JSONDecoder().raw_decode(answer, i)
                i = answer.find("{", end)
            except ValueError:
                i = answer.find("{", i + 1)
        if found is None:
            raise ValueError("JSON이 없는 답")
        return found

    try:
        return last(llm(prompt))
    except ValueError:
        return last(llm(prompt))


def _p(answer: dict) -> float:
    p = answer.get("p")
    return min(1.0, max(0.0, float(p))) if isinstance(p, (int, float)) else 0.0


def _same(llm, was: date, when: date, a: list[str], b: list[str]) -> tuple[bool, float]:
    answer = _ask(
        llm, SAME_PROMPT.format(da=was, db=when, a="\n".join("- " + t for t in a), b="\n".join("- " + t for t in b))
    )
    return answer.get("same") is True, _p(answer)


def _new(llm, was: date, when: date, a: list[str], b: list[str]) -> tuple[bool, float]:
    """같은 이야기이고 새 사실이 있는가(둘 다 예일 때만 True)."""
    answer = _ask(
        llm, NEW_PROMPT.format(da=was, db=when, a="\n".join("- " + t for t in a), b="\n".join("- " + t for t in b))
    )
    return answer.get("same") is True and answer.get("new") is True, _p(answer)


def _one(judge, when: date, terms: list[str], heads: list[str]) -> bool:
    prompt = ONE_PROMPT.format(day=when, terms=", ".join(terms[:5]), titles="\n".join("- " + t for t in heads))
    return _ask(judge, prompt).get("one") is True


def _numbered(heads: list[tuple[str, str, str]]) -> str:
    return "\n".join(f"{i}. {t}" for i, (_, t, _) in enumerate(heads, 1))


def _index(x, lo: int, hi: int) -> int | None:
    """AI가 고른 번호(1부터)가 lo~hi 안의 정수면 0부터의 번호로. 아니면 None(범위 밖 번호는 버린다)."""
    return x - 1 if isinstance(x, int) and not isinstance(x, bool) and lo <= x <= hi else None


def _line(llm, when: date, heads: list[tuple[str, str, str]]) -> tuple[str | None, list[int]]:
    """(우리말 한 줄, 더 고른 제목의 번호(0부터, 대표 0은 빼고 최대 MORE개))."""
    answer = _ask(llm, LINE_PROMPT.format(day=when, more=MORE, titles=_numbered(heads)))
    picked = answer.get("more") if isinstance(answer.get("more"), list) else []
    more = [i for i in dict.fromkeys(_index(x, 2, len(heads)) for x in picked) if i is not None][:MORE]
    return " ".join(str(answer.get("title") or "").split())[:60] or None, more


def _ties(judge, when: date, heads: list[tuple[str, str, str]]) -> dict | None:
    """heads(대표 + 더 고른 제목) 중 지표 · 연준(TIES)을 직접 말하는 제목: {점 id: 제목 번호(0부터)}.
    답이 깨지면 None(판정 전으로 남아 다시 보기가 채운다. 틀린 선보다 없는 선)."""
    try:
        answer = _ask(
            judge,
            TIE_PROMPT.format(
                day=when, targets="".join(f"- {k}: {v}\n" for k, v in TIES.items()), titles=_numbered(heads)
            ),
        )
    except ValueError:
        return None
    if not isinstance(answer.get("ties"), list):
        return None
    tied: dict[str, int] = {}
    for t in answer["ties"]:
        i = _index(t.get("headline"), 1, len(heads)) if isinstance(t, dict) else None
        if i is not None and t.get("id") in TIES:
            tied.setdefault(t["id"], i)
    return tied


def _mine(day: dict, terms: list[str]) -> set[int]:
    """이야기 낱말이 2개 이상 든 그날 제목. 두 낱말 묶음은 그 안의 낱말과 합쳐 하나로 센다(quantum computing은 하나).
    낱말은 제목 글에서 다시 찾는다: count()는 붙임표 낱말을 한 낱말로 세서 NSA 기사의 'quantum-safe'에서 quantum을 못 본다."""
    pairs, singles, out = [t for t in terms if " " in t], {t for t in terms if " " not in t}, set()
    for i in set().union(*(day["at"].get(t, set()) for t in terms)):
        text = " " + " ".join(re.findall(r"[a-z]+", day["titles"][i][1].lower())) + " "
        hit = [p for p in pairs if f" {p} " in text]
        rest = {w for w in singles if f" {w} " in text} - set(" ".join(hit).split())
        if len(hit) + len(rest) >= 2:
            out.add(i)
    return out


def _write_line(conn, day: dict, when: date, story_id: int, lead: str, terms: list[str], where: set[int], p, llm,
                judge, names: dict | None) -> int:  # fmt: skip
    """이야기에 그날 한 줄을 적는다: 우리말 한 줄 · 대표 제목 · 더 고른 제목(more) · 지표 판정(tied). 이름이 나온 회사도 붙인다.
    n은 그날 lead(대표 낱말, 붙은 묶음이면 그 묶음의 것) 건수. lead는 term에 남아 마감이 같은 낱말로 다시 센다.
    한 줄을 받지 못하면 적지 않고 0. 그날 줄이 이미 있으면 다시 쓴다(마감, p · term은 그대로)."""
    top = _headlines(day, terms, where, CANDIDATES)
    title, more = _line(llm, when, top)
    if not title:
        return 0
    chosen = [top[0]] + [top[i] for i in more]
    tied = _ties(judge, when, chosen)
    domain, head, url = top[0]
    conn.execute(
        "INSERT INTO story_line (story_id, day, title, headline, source, url, n, p, extracted_by, more, tied, term) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (story_id, day) DO UPDATE SET "
        "title = EXCLUDED.title, headline = EXCLUDED.headline, source = EXCLUDED.source, url = EXCLUDED.url, "
        "n = EXCLUDED.n, extracted_by = EXCLUDED.extracted_by, more = EXCLUDED.more, tied = EXCLUDED.tied",
        (story_id, when, title, head, domain, url, len(day["at"].get(lead, ())), p, getattr(llm, "model", None),
         Jsonb([{"headline": h, "source": d, "url": u} for d, h, u in chosen[1:]]),
         None if tied is None else Jsonb(tied), lead),
    )  # fmt: skip
    for cik, ticker in companies(day, names, terms, where):  # 이어진 날의 제목에 새로 이름이 나온 회사도 붙인다
        conn.execute(
            "UPDATE story SET ciks = ciks || %s::bigint, tickers = tickers || %s::text WHERE id = %s AND NOT (%s = ANY(ciks))",
            (cik, ticker, story_id, cik),
        )
    return 1


def alive(conn, asof: date) -> list[dict]:
    """asof에 살아 있는 이야기: 마지막 줄이 붙은 날(hot)에서 FADE_DAYS일이 안 지난 것. story의 칸 + hot.
    닫힌 이야기(같은 낱말의 다른 일이 시작됨)는 닫힌 날부터 빠진다."""
    return conn.execute(
        "SELECT s.*, max(l.day) AS hot FROM story s JOIN story_line l ON l.story_id = s.id AND l.day <= %s "
        "WHERE s.opened <= %s AND (s.closed IS NULL OR s.closed > %s) GROUP BY s.id HAVING max(l.day) > %s ORDER BY s.id",
        (asof, asof, asof, asof - timedelta(days=FADE_DAYS)),
    ).fetchall()


def companies(day: dict, names: dict | None, terms: list[str], where: set[int]) -> list[tuple[int, str]]:
    """이야기의 회사: 묶인 낱말이 상장사 이름이거나, 그날 이야기 제목(where)의 WITH 이상에 이름이 나온 상장사.
    소문자로 흔히 쓰는 낱말은 뺀다. day: count()의 결과. names: company_names()의 결과, 또는 그것을 돌려주는 함수(이때 처음 부른다)."""
    if not names or not where:
        return []
    if callable(names):
        names = names()
    at = day["at"]
    often = [t for t in names if t not in terms and t in at and len(at[t] & where) >= WITH * len(where)]
    found = [names[t] for t in [*terms, *sorted(often)] if t in names and day["lower"][t] / len(at[t]) < LOWER]
    return list(dict.fromkeys(found))


def retag(conn, read, names: dict, since: date) -> int:
    """since 뒤로 줄이 붙은 날의 제목을 다시 읽어(read) 이야기에 회사를 붙인다. 규칙이 생기기 전에 만든 이야기용, AI는 부르지 않는다.
    그날 이야기 제목 = 대표 낱말이 든 제목(이어 갈 때와 같다). 돌려주는 값: 새로 붙인 회사 수."""
    rows = conn.execute(
        "SELECT l.day, s.id, s.lead, s.terms FROM story_line l JOIN story s ON s.id = l.story_id "
        "WHERE l.day >= %s ORDER BY l.day, s.id",
        (since,),
    ).fetchall()
    added = 0
    for when in sorted({r["day"] for r in rows}):
        day = count(read(when))
        for r in [r for r in rows if r["day"] == when]:
            for cik, ticker in companies(day, names, r["terms"], day["at"].get(r["lead"], set())):
                added += conn.execute(
                    "UPDATE story SET ciks = ciks || %s::bigint, tickers = tickers || %s::text "
                    "WHERE id = %s AND NOT (%s = ANY(ciks))",
                    (cik, ticker, r["id"], cik),
                ).rowcount
    return added


def recheck(conn, read, llm, judge, today: date, days: int = RECHECK_DAYS, names: dict | None = None) -> dict:
    """한 번 다시 보기(2026-12-07 규칙이 생기기 전의 날들): 지난 days일 동안 살아 있던 이야기를 새 규칙으로 다시 본다. 크론이 아니다.
    줄이 있는 날: 비어 있는 '더 고른 제목'(more) · '지표 판정'(tied)만 채운다(있던 내용은 바꾸지 않는다).
    줄이 없는 날: 이야기 낱말 2개 이상이 든 제목이 MIN_N건 이상이면 새 사실이 있는지 묻고, 예면 줄을 붙인다.
    새 이야기는 열지 않는다. 두 번 돌려도 줄이 늘지 않는다.
    돌려주는 값: {"days"(제목을 읽은 날), "lines"(붙인 줄), "more" · "tied"(채운 줄), "asked"(새 사실이 있는지 물은 횟수)}."""
    n = dict.fromkeys(("days", "lines", "more", "tied", "asked"), 0)
    for when in [today - timedelta(days=i) for i in range(days, 0, -1)]:
        living = alive(conn, when)
        if not living or not (rows := read(when)):
            continue
        day = count(rows)
        n["days"] += 1
        for s in living:
            line = conn.execute(
                "SELECT headline, source, url, more, tied FROM story_line WHERE story_id = %s AND day = %s",
                (s["id"], when),
            ).fetchone()
            if line is None:
                mine = _mine(day, s["terms"])
                if len(mine) < MIN_N:
                    continue
                old = conn.execute(
                    "SELECT day, headline FROM story_line WHERE story_id = %s AND day < %s ORDER BY day DESC LIMIT 3",
                    (s["id"], when),
                ).fetchall()
                yes, p = _new(judge, old[0]["day"], when, [r["headline"] for r in old],
                              [t for _, t, _ in _headlines(day, s["terms"], mine, 3)])  # fmt: skip
                n["asked"] += 1
                if yes:
                    n["lines"] += _write_line(
                        conn, day, when, s["id"], s["lead"], s["terms"], mine, p, llm, judge, names
                    )
                continue
            first = (line["source"], line["headline"], line["url"])
            more = line["more"]
            if more is None:  # 후보: 적어 둔 대표 제목 + 그날 이야기 제목(대표 낱말이나 낱말 2개 이상이 든 것)
                where = day["at"].get(s["lead"], set()) | _mine(day, s["terms"])
                top = [first] + [h for h in _headlines(day, s["terms"], where, CANDIDATES) if h[1] != first[1]]
                picked = _line(llm, when, top[:CANDIDATES])[1]
                more = [{"headline": top[i][1], "source": top[i][0], "url": top[i][2]} for i in picked]
                n["more"] += conn.execute(
                    "UPDATE story_line SET more = %s WHERE story_id = %s AND day = %s AND more IS NULL",
                    (Jsonb(more), s["id"], when),
                ).rowcount
            if line["tied"] is None:
                tied = _ties(judge, when, [first] + [(m["source"], m["headline"], m["url"]) for m in more])
                if tied is not None:
                    n["tied"] += conn.execute(
                        "UPDATE story_line SET tied = %s WHERE story_id = %s AND day = %s AND tied IS NULL",
                        (Jsonb(tied), s["id"], when),
                    ).rowcount
        conn.commit()
    return n


def _one_day(conn, when: date, rows: list, llm, judge, names, n: dict, partial: bool = False) -> None:
    """하루치: 낱말 건수를 적고, 살아 있는 이야기를 잇고, 새 이야기를 연다.
    partial: 오늘 지금까지의 제목(15분마다). 건수를 잠정으로 적고, 그날 줄이 이미 있는 이야기에는 줄을 쓰지 않는다.
    아니면 하루 전체(마감): 확정 건수를 적고, 그날 앞선 실행이 쓴 줄을 하루 전체 제목으로 다시 쓴다.
    같은 질문은 그날 한 번만 AI에게 묻고(story_ask), 하루 상한(MAX_NEW · MAX_ASK)은 그날 모든 실행의 합이다."""
    day = count(rows)
    at = day["at"]
    before = [
        r["day"]
        for r in conn.execute(
            "SELECT DISTINCT day FROM term_day WHERE day < %s AND NOT partial ORDER BY day DESC LIMIT %s",
            (when, BASE_DAYS),
        )
    ]
    conn.execute("DELETE FROM term_day WHERE day = %s AND partial", (when,))
    conn.cursor().executemany(
        "INSERT INTO term_day (term, day, n, partial) VALUES (%s, %s, %s, %s)",
        [(t, when, len(w), partial) for t, w in at.items() if len(w) >= STORE_MIN],
    )
    if len(before) < MIN_BASE_DAYS:
        return
    base = _past(conn, before, [t for t, w in at.items() if len(w) >= MIN_N])
    # 그날 앞선 실행이 연 이야기와 물은 횟수(하루 상한은 그날 모든 실행의 합)
    today = conn.execute("SELECT * FROM story WHERE opened = %s AND closed IS NULL ORDER BY id", (when,)).fetchall()
    asked = conn.execute(
        "SELECT count(*) AS c FROM story_ask WHERE day = %s AND kind <> 'one'", (when,)
    ).fetchone()["c"]  # fmt: skip
    start, written = asked, set()  # 이 실행이 줄을 쓴 이야기

    def once(kind: str, key: str, ask, *args, capped: bool = True) -> tuple[bool, float | None] | None:
        """ask(*args)를 그날 한 번만 묻는다(답을 story_ask에 적는다). ask는 (예/아니오, p) 또는 예/아니오만 돌려준다.
        capped: 하루 MAX_ASK를 다 썼으면 묻지 않고 None. 답이 깨지면(ValueError) 적지 않고 그대로 올린다(다음 실행이 다시 묻는다)."""
        nonlocal asked
        r = conn.execute(
            "SELECT yes, p FROM story_ask WHERE day = %s AND kind = %s AND key = %s", (when, kind, key)
        ).fetchone()
        if r:
            return r["yes"], None if r["p"] is None else float(r["p"])
        if capped and asked >= MAX_ASK:
            return None
        answer = ask(*args)
        yes, p = answer if isinstance(answer, tuple) else (answer, None)
        conn.execute(
            "INSERT INTO story_ask (day, kind, key, yes, p) VALUES (%s, %s, %s, %s, %s)", (when, kind, key, yes, p)
        )
        asked += kind != "one"
        return yes, p

    def heads(terms: list[str], where: set[int]) -> list[str]:
        return [t for _, t, _ in _headlines(day, terms, where, 3)]

    def has_line(story_id: int) -> bool:
        return bool(
            conn.execute("SELECT 1 FROM story_line WHERE story_id = %s AND day = %s", (story_id, when)).fetchone()
        )

    def add_line(story_id: int, lead: str, terms: list[str], where: set[int], p: float | None) -> int:
        if has_line(story_id):
            return 0  # 그날 줄이 이미 있다(앞선 실행 · 이 실행). 마감이 끝에서 하루 전체 제목으로 다시 쓴다
        wrote = _write_line(conn, day, when, story_id, lead, terms, where, p, llm, judge, names)
        if wrote:
            written.add(story_id)
        return wrote

    def open_story(lead: str, terms: list[str], where: set[int], normal: int) -> int:
        tied = companies(day, names, terms, where)
        row = conn.execute(
            "INSERT INTO story (lead, terms, opened, base, ciks, tickers) VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (lead, opened) DO NOTHING RETURNING id",
            (lead, terms, when, normal, [cik for cik, _ in tied], [t for _, t in tied]),
        ).fetchone()
        if row is None:
            return 0
        if add_line(row["id"], lead, terms, where, None):
            return 1
        conn.execute("DELETE FROM story WHERE id = %s", (row["id"],))  # 한 줄을 받지 못한 이야기는 만들지 않는다
        return 0

    # 이어 가기: 살아 있는 이야기의 대표 낱말이 다시 튄 날, 또는 이야기 낱말 2개 이상이 든 제목이 MIN_N건 이상인 날에만 AI에게 묻는다
    held: set[str] = set()  # 살아 있는 이야기가 쥐고 있는 낱말(이 낱말로는 새 이야기를 열지 않는다)
    living = []  # 오늘도 살아 있는 이야기(닫힌 것 제외)

    def last_of(story_id: int) -> tuple[date, list[str]]:
        rows = conn.execute(
            "SELECT day, headline FROM story_line WHERE story_id = %s ORDER BY day DESC LIMIT 3", (story_id,)
        ).fetchall()
        return rows[0]["day"], [r["headline"] for r in rows]

    was_alive = alive(conn, when - timedelta(days=1))
    # 잦아들어 사라진 이야기는 닫아 둔다. 안 닫으면 같은 낱말이 다시 튄 날(다음 달 CPI) 건수 때문에 되살아나 새 이야기와 겹친다
    conn.execute(
        "UPDATE story SET closed = %s WHERE closed IS NULL AND opened < %s AND NOT (id = ANY(%s))",
        (when, when, [s["id"] for s in was_alive]),
    )
    for s in was_alive:
        if s["closed"] == when:  # 그날 앞선 실행이 닫은 이야기(같은 낱말의 다른 일이 열렸다)
            held |= set(s["terms"])
            continue
        lead, here = s["lead"], len(at.get(s["lead"], ()))
        recent = _past(conn, before[:RESPIKE_DAYS], [lead])[lead]
        if here >= MIN_N and here >= KEEP * (s["base"] + 1) and here >= RESPIKE * recent:
            # 오늘 그 낱말의 제목에 가장 많이 함께 나온 낱말로 대표 제목을 고른다. 옛 이야기의 낱말로 고르면 옛 일의 남은 기사가
            # 앞에 와서 다른 일도 같다고 답한다(테슬라: roadster로 고르니 45건 중 두 건뿐인 로드스터 기사가 맨 위, 나머지는 합병)
            share = {t: len(w & at[lead]) for t, w in at.items() if t != lead and len(w) >= MIN_N}
            terms = [lead] + sorted((t for t in share if share[t] >= OVERLAP * here), key=lambda t: (-share[t], t))[:4]
            was, old = last_of(s["id"])
            same, p = once("same", str(s["id"]), _same, judge, was, when, old, heads(terms, at[lead]), capped=False)
            if same:
                n["lines"] += add_line(s["id"], lead, terms, at[lead], p)
            else:  # 같은 낱말의 다른 일: 옛 이야기를 닫고 그 낱말로 새 이야기를 연다(평소는 옛 이야기의 것 그대로)
                conn.execute("UPDATE story SET closed = %s WHERE id = %s", (when, s["id"]))
                n["stories"] += open_story(lead, terms, at[lead], s["base"])
                held |= set(s["terms"]) | set(terms)
                continue
        elif len(mine := _mine(day, s["terms"])) >= MIN_N and not has_line(s["id"]):
            # 그날 줄이 이미 있으면 새 사실을 묻지 않는다(줄을 더 붙일 수 없다. 앞선 실행에서 묶음이 붙어 낱말이 늘어난 날)
            was, old = last_of(s["id"])
            got = once("new", str(s["id"]), _new, judge, was, when, old, heads(s["terms"], mine))
            if got and got[0]:
                n["lines"] += add_line(s["id"], lead, s["terms"], mine, got[1])
        held |= set(s["terms"])
        living.append(s)
    for s in today:  # 그날 앞선 실행이 연 이야기: 그 낱말로 다시 열지 않고, 닿는 묶음은 후속인지 묻는다
        held |= set(s["terms"])
        living.append(s)

    # 거르기: 낱말만 같고 한 사건이 아닌 묶음(play · earnings)은 버린다
    found = []
    for c in [c for c in clusters(day, base) if not held & set(c["terms"])][: MAX_NEW * 2]:
        shown = [t for _, t, _ in _headlines(day, c["terms"], c["titles"])]
        if once("one", c["lead"], _one, judge, when, c["terms"], shown, capped=False)[0]:
            found.append(c)
        else:
            n["dropped"] += 1

    # 살아 있는 이야기와 닿는 묶음은 그 후속인지 묻는다: 낱말 조각을 공유하거나(anthropic ipo 이야기와 anthropic · ipo · debut 묶음),
    # 묶음 제목의 OVERLAP 이상에 그 이야기의 낱말이 있다(이야기의 낱말은 다음 날 평소가 올라 다시 튀지 않으므로 묶음에는 없다)
    def words(terms: list[str]) -> set[str]:
        return set(" ".join(terms).split())

    def touch(c: dict, s: dict) -> tuple[float, int]:
        hit = len(c["titles"] & set().union(*(at.get(t, set()) for t in s["terms"]))) / len(c["titles"])
        return (hit if hit >= OVERLAP else 0.0, len(words(c["terms"]) & words(s["terms"])))

    for c in found[:]:
        near = sorted(living, key=lambda s: touch(c, s), reverse=True)[:2]
        for s in [s for s in near if any(touch(c, s))]:
            was, old = last_of(s["id"])
            got = once("join", f"{s['id']}:{c['lead']}", _same, judge, was, when, old, heads(c["terms"], c["titles"]))
            if got is None:
                break
            if got[0]:  # 그날 줄이 이미 있으면 낱말만 더한다
                s["terms"] = s["terms"] + [t for t in c["terms"] if t not in s["terms"]]
                conn.execute("UPDATE story SET terms = %s WHERE id = %s", (s["terms"], s["id"]))
                n["lines"] += add_line(s["id"], c["lead"], c["terms"], c["titles"], got[1])
                found.remove(c)
                break

    # 같은 날 제목이 조금 겹치는 두 묶음은 같은 이야기일 수 있다(encryption 과 quantum). 대표 낱말이 닮은 묶음도 묻는다(midterm 과 midterms)
    i = 0
    while i < len(found):
        j = i + 1
        while j < len(found):
            a, b = found[i], found[j]
            near = a["titles"] & b["titles"] or a["lead"].startswith(b["lead"]) or b["lead"].startswith(a["lead"])
            pair = " ".join(sorted((a["lead"], b["lead"])))
            got = near and once(
                "pair", pair, _same, judge, when, when, heads(a["terms"], a["titles"]), heads(b["terms"], b["titles"])
            )
            if got and got[0]:
                a["terms"] = sorted(set(a["terms"]) | set(b["terms"]), key=lambda t: (-len(at[t]), t))
                a["titles"] |= b["titles"]
                a["lead"] = max(a["lead"], b["lead"], key=lambda t: (len(at[t]), t))
                del found[j]
                continue
            j += 1
        i += 1
    n["asked"] += asked - start

    room = MAX_NEW - len(today)  # 하루 MAX_NEW개에서 그날 앞선 실행이 연 만큼 뺀다
    for c in sorted(found, key=lambda c: (-len(c["titles"]), c["lead"]))[: max(0, room)]:
        n["stories"] += open_story(c["lead"], c["terms"], c["titles"], base[c["lead"]])

    # 마감: 그날 앞선 실행이 쓴 줄을 하루 전체 제목으로 다시 쓴다. n은 그 줄을 쓴 낱말(term)로 다시 센다(붙은 묶음의 낱말일 수 있다).
    # 그날 닫힌 이야기의 줄은 화면에 안 나가니 다시 쓰지 않는다
    if not partial:
        for s in conn.execute(
            "SELECT s.id, coalesce(l.term, s.lead) AS term, s.terms FROM story_line l JOIN story s ON s.id = l.story_id "
            "WHERE l.day = %s AND (s.closed IS NULL OR s.closed > l.day) ORDER BY s.id",
            (when,),
        ).fetchall():
            where = at.get(s["term"], set()) | _mine(day, s["terms"])
            if s["id"] not in written and where:
                _write_line(conn, day, when, s["id"], s["term"], s["terms"], where, None, llm, judge, names)


def sync(conn, read, llm, today: date, since: date = START, names=None, judge=None) -> dict:
    """since부터 today 전날까지, 아직 마감하지 않은 날의 제목을 하루 전체 받아 낱말을 세고 이야기를 만들거나 잇는다(마감).
    두 번 돌려도 늘지 않는다. names: company_names()의 결과, 또는 그것을 돌려주는 함수(줄을 쓸 때 처음 부른다. 없으면 회사를 붙이지 않는다).
    judge: 예/아니오(같은 이야기인지 · 한 사건인지)를 묻는 AI(없으면 llm).
    돌려주는 값: {"days", "stories", "lines", "asked", "dropped"} 마감한 날 · 새 이야기 · 이어 붙인 줄 · 같은지 물은 횟수 · 한 사건이 아니라 버린 묶음."""
    n = dict.fromkeys(("days", "stories", "lines", "asked", "dropped"), 0)
    done = {r["day"] for r in conn.execute("SELECT DISTINCT day FROM term_day WHERE NOT partial")}
    when = since
    while when < today:
        if when not in done and (rows := read(when)):
            _one_day(conn, when, rows, llm, judge or llm, names or {}, n)
            conn.commit()
            n["days"] += 1
        when += timedelta(days=1)
    return n


def sync_now(conn, gal, llm, now: datetime, since: date = START, names=None, judge=None) -> dict:
    """15분마다: UTC 자정 + CLOSE_AFTER가 지난 날까지 마감하고(sync), 오늘(UTC) 지금까지의 제목으로 이야기를 열고 잇는다.
    now: UTC 시각(시간대 없는 datetime). gal: 하루치 gal(day)와 분 단위 gal.minutes(분들)를 둘 다 받는다(Gal).
    자정 + CLOSE_AFTER 전에는 어제를 마감하기 전이라 오늘 것도 세지 않는다(마감 전 날과 오늘이 같은 낱말로 따로 열리지 않게).
    이미 마감된 날(하루 한 번 돌던 옛 코드가 UTC 하루가 끝나기 전에 센 날)도 세지 않는다.
    돌려주는 값: sync의 값(오늘 것 포함) + "titles"(오늘 지금까지 센 제목 수, 세지 않았으면 0)."""
    closed = (now - CLOSE_AFTER).date()
    n = sync(conn, gal, llm, closed, since, names, judge)
    done = conn.execute("SELECT 1 FROM term_day WHERE day = %s AND NOT partial LIMIT 1", (now.date(),)).fetchone()
    rows = collect(conn, gal, now) if closed == now.date() >= since and not done else []
    if rows:
        _one_day(conn, now.date(), rows, llm, judge or llm, names or {}, n, partial=True)
        conn.commit()
    return {**n, "titles": len(rows)}


def read(conn, asof: date) -> list[dict]:
    """asof에 살아 있는 이야기들(그래프의 점이 된다). 모든 값은 그날까지 적힌 것만으로 계산한다.
    [{"id", "lead", "terms", "opened", "hot", "base", "n"(마지막으로 마감한 날의 건수. 그 뒤에 연 이야기는 연 날 지금까지의 건수),
      "size"(n ÷ (base + 1)), "peak"(지난 PEAK_DAYS일 중 가장 많이 센 날 ÷ (base + 1). 마감 전 건수도 넣는다. 화면이 이야기를 줄 세우는 값),
      "tickers" · "ciks"(묶인 낱말 중 상장사), "spark": [[날, 건수]],
      "lines": [{"day", "title", "headline", "source", "url", "n", "p", "more"(더 고른 제목들 또는 None), "tied"({점 id: 제목 번호} 또는 None)}]}]
    마감 전 건수(partial)는 마감 뒤에 연 이야기의 n · spark에만 쓴다: 어제부터 이어진 이야기가 UTC 자정마다 줄어 보이지 않게."""
    last = conn.execute("SELECT max(day) AS d FROM term_day WHERE day <= %s AND NOT partial", (asof,)).fetchone()["d"]
    out = []
    for s in alive(conn, asof):
        fresh = last is None or s["opened"] > last
        counted = conn.execute(
            "SELECT day, n, partial FROM term_day WHERE term = %s AND day >= %s AND day <= %s ORDER BY day",
            (s["lead"], s["opened"] - timedelta(days=BASE_DAYS * 2), asof),
        ).fetchall()
        spark = [r for r in counted if fresh or not r["partial"]]
        now = next((r["n"] for r in spark if r["day"] == (s["opened"] if fresh else last)), 0)
        top = max((r["n"] for r in counted if r["day"] > asof - timedelta(days=PEAK_DAYS)), default=0)
        lines = conn.execute(
            "SELECT day, title, headline, source, url, n, p, more, tied FROM story_line "
            "WHERE story_id = %s AND day <= %s ORDER BY day",
            (s["id"], asof),
        ).fetchall()
        out.append({"id": s["id"], "lead": s["lead"], "terms": s["terms"], "opened": s["opened"], "hot": s["hot"],
                    "base": s["base"], "n": now, "size": round(now / (s["base"] + 1), 2), "peak": round(top / (s["base"] + 1), 2), "tickers": s["tickers"],
                    "ciks": s["ciks"],
                    "spark": [[r["day"], r["n"]] for r in spark],
                    "lines": [{**r, "p": None if r["p"] is None else float(r["p"])} for r in lines]})  # fmt: skip
    return out

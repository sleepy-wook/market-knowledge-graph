"""그날의 그래프: 점, 그날 살아 있는 선, 점의 점수. 날짜를 바꾸면 그날까지 알려진 것만으로 다시 계산한다.

점    지표 · 연준(회의마다가 아니라 하나) · 뉴스 사건(선이 있으면 1년, 없으면 30일) · 회사 · 큰 고객 · 회사 공시 속보(8-K, 90일)
      · 이야기(일반 뉴스 제목에서 튄 낱말 묶음. 기사가 평소로 돌아온 채 30일이 지나면 빠진다. 아직 선이 없다)
선    연준법 선은 늘, 연준 선은 그날 기준 가장 최근에 읽은 성명이 말할 때만, 10-K 선(고객 · 영향받는 지표)은 그날 기준 최근 10-K 것만(지표 선은 인용에 그 지표 낱말이 있을 때만),
      기사 · 사건 목록의 선은 남되 1년에 걸쳐 흐려진다
점수  (연결 + 움직임 + 최근성) ÷ 3. 셋 다 0~1이고 세면 나오는 숫자다(AI가 매기지 않는다)
      이야기의 움직임은 크기(그날 건수 ÷ 생기기 전의 평소)를 BIG_STORY로 나눈 것
"""

import re
from datetime import date, timedelta

from onto import flow, story
from onto.sec import archive_url

SPAN = 91  # 움직임을 재는 기간(날)
BIG_MOVE = 3  # 평소 움직임의 이 배수면 움직임 1
FULL_WEIGHT = 9  # 선 무게 합이 이만큼이면 연결 1(센 선 셋)
RECENT_DAYS = 180  # 마지막 새 사실에서 이만큼 지나면 최근성 0
FADE_DAYS, FADE_FLOOR = 365, 0.25  # 손으로 넣은 선이 흐려지는 기간과 바닥
NEWS_DAYS = 120  # 선이 있는 뉴스 사건이 그래프에 남는 기간(365일이면 봄 사건이 겨울 지도를 차지했다)
LOOSE_DAYS = 30  # 선이 없는 뉴스 사건이 남는 기간
VIEW_START = date(2026, 1, 1)  # 화면 시간 띠의 왼쪽 끝(자료는 flow.START부터 있다)
BIG_STORY = 5  # 이야기의 크기(평소의 몇 배)가 이만큼이면 움직임 1
WEEK = 7  # 일간 지표의 짧은 움직임을 재는 기간(날). 월간 지표는 재지 않는다
MOVED = 0.5  # 7일 움직임이 이만큼(평소 7일 움직임의 1.5배)이면 그 지표와 이어진 이야기를 맨 위로
SOON = 7  # asof부터 이만큼(날) 안의 일정(FOMC)을 지도 맨 위에
LOUD = 3  # 이야기의 낱말이 지난 7일 중 하루라도 평소의 이 배수 이상 나오면, 새 소식이 없어도 지금 이야기
FILING_DAYS = 90  # 회사 공시 속보(8-K)가 남는 기간
# 8-K 항목 번호 → 점 이름(앞에 있는 것이 먼저). 주총 표결(5.07)과 첨부(9.01)만 있는 공시는 점이 되지 않는다
FILING_ITEMS = {"2.02": "실적 발표", "2.01": "인수 · 매각", "1.01": "중요 계약", "5.02": "임원 교체"}
FILING_SKIP = {"5.07", "9.01"}
_EVER = date(1900, 1, 1)
# 10-K 선(지표 → 회사)은 인용에 그 지표를 가리키는 낱말이 있을 때만 긋는다(AI가 고른 인용을 코드가 한 번 더 거른다).
# 목록에 없는 지표는 거르지 않는다
EXPOSURE_WORDS = {
    sid: re.compile(p, re.IGNORECASE)
    for sid, p in {
        "dollar": r"dollar|currenc|exchange rate",
        "cpi": r"inflation|consumer price|\bcpi\b",
        "cpi_energy": r"energy|fuel|\boil\b|natural gas|electricit",
        "brent": r"\boil\b|crude|fuel|energy|petroleum",
        "policy": r"interest rate|federal reserve|monetary polic|federal funds",
        "y2": r"interest rate|treasury|yield",
        "y10": r"interest rate|treasury|yield",
        "unrate": r"unemploy|labor market|employment",
    }.items()
}
# 이야기의 낱말이 이 낱말과 같으면 그 점으로 선을 긋는다(AI 없이). jobs · rates · energy처럼 혼자서는 흔한 낱말은 넣지 않는다
STORY_WORDS = {
    "series:cpi": {"cpi", "us cpi", "core cpi", "inflation", "consumer prices"},
    "series:brent": {"brent", "brent crude", "oil prices", "oil price", "crude oil"},
    "series:y10": {"year treasury", "treasury yield", "treasury yields"},
    "fed": {"fed", "federal reserve", "fomc", "fed hikes", "fed cuts", "rate hike", "rate cut"},
    "series:unrate": {"jobs report", "payrolls", "unemployment", "jobless claims"},
    "series:dollar": {"dollar index", "dxy"},
    "series:btc": {"bitcoin", "crypto", "cryptocurrency", "btc"},
}


def _value(points: list, d: date):
    """d까지 알려진 마지막 값(없으면 None). points: [[알려진 날, 값]] 날짜 순."""
    v = None
    for known, value in points:
        if known > d:
            break
        v = value
    return v


def _scale(points: list, asof: date, span: int = SPAN, step: int = 30) -> float:
    """평소 움직임: 그날까지 step일마다 잰 span일 변화 크기의 평균. 잰 것이 6개가 안 되면 0(움직임을 매기지 않는다)."""
    if not points:
        return 0.0
    moves, t = [], points[0][0] + timedelta(days=span)
    while t <= asof:
        a, b = _value(points, t - timedelta(days=span)), _value(points, t)
        if a is not None and b is not None:
            moves.append(abs(b - a))
        t += timedelta(days=step)
    return sum(moves) / len(moves) if len(moves) >= 6 else 0.0


def _move(points: list, a: date, b: date, asof: date, span: int = SPAN, step: int = 30) -> float:
    """a에서 b까지 움직인 폭을 평소 span일 움직임의 BIG_MOVE배로 나눈 것(0~1)."""
    va, vb, scale = _value(points, a), _value(points, b), _scale(points, asof, span, step)
    if va is None or vb is None or not scale:
        return 0.0
    return min(1.0, abs(vb - va) / (scale * BIG_MOVE))


def read(conn, asof: date | None = None, today: date | None = None) -> dict:
    """asof(기본: 오늘)의 그래프.
    {"asof", "first", "last", "nodes": [{"id", "type", "label", "score", "parts": {"links", "move", "recent"}, ...}],
     "upcoming": [{"kind", "day", "title", "url"}](asof부터 SOON일 안의 일정),
     "links": [{"from", "to", "kind", "strength", "pull"(세기 × 흐림), "stated", "quote", "verified", "source", "url"}]}
    type: indicator · fed · event · company · listed(이야기 제목에 이름이 나온 상장사. 공시는 받지 않았다) · customer · filing(8-K) · story(낱말 묶음: size · peak · n · base · tickers · spark · lines · last · now · moved · moved_by · top).
    이야기의 now: 지난 WEEK일 안에 새 소식(줄)이 붙었거나 낱말이 평소의 LOUD배 이상 나온 것(아니면 조용해진 이야기).
    top: now이면서 이어진 일간 지표의 7일 움직임이 MOVED 이상.
    지표의 week: 일간 지표의 지난 WEEK일 {move(0~1), change, pct}, 월간 지표는 None.
    kind: fed(성명: AI가 뽑은 원인 · 결정 문장 · 지표 이름이 나온 문장) · law(연준법 2A조의 목표) · article(기사 · 사건 목록) · customer · exposure(10-K) · filing(이 회사의 공시)
          · story(이야기의 낱말이 지표 이름이거나 이야기에 붙은 회사가 그래프의 회사. "match"에 그 낱말 · 티커).
    수량 · 금액 · 계좌는 나가지 않는다(계획은 '계획 있는 종목' 표시만)."""
    today = today or date.today()
    asof = min(asof or today, today)
    data = flow.read(conn, asof, since=_EVER)
    points = {s["id"]: [[k, float(v)] for k, v in s["points"]] for s in data["series"]}
    events = {"event:" + e["key"]: e for e in data["events"]}
    nodes: dict[str, dict] = {}
    own: dict[str, date] = {}  # 점 자신의 마지막 새 사실(사건 날 · 결정 날 · 공시 날)

    # 점: 지표
    for s in data["series"]:
        pts = points[s["id"]]
        now = _value(pts, asof)
        if now is None:
            continue
        before = _value(pts, asof - timedelta(days=SPAN))
        year = [p for p in pts if p[0] > asof - timedelta(days=365)]
        week = None  # 일간 지표만: 지난 WEEK일 움직임(0~1), 그 변화와 %(단위가 %인 지표는 %p라 % 없음)
        if not flow.SERIES.get(s["id"], (None,) * 5)[4]:
            ago = _value(pts, asof - timedelta(days=WEEK))
            if ago is not None:
                week = {"move": round(_move(pts, asof - timedelta(days=WEEK), asof, asof, WEEK, WEEK), 3),
                        "change": round(now - ago, 2),
                        "pct": None if s["unit"] == "%" or not ago else round((now / ago - 1) * 100, 1)}  # fmt: skip
        nodes["series:" + s["id"]] = {
            "type": "indicator", "label": s["name"], "value": now, "unit": s["unit"],
            "change": None if before is None else round(now - before, 2),
            "usual": round(_scale(pts, asof), 4),  # 평소 SPAN일 움직임(0이면 아직 잴 수 없음)
            "week": week,
            "spark": [[k, v] for k, v in year[:: max(1, len(year) // 60)]],
            "source": s["source"], "url": s["url"],
        }  # fmt: skip

    # 점: 연준(가장 최근 결정을 적는다)과 최근 1년의 손으로 넣은 사건
    fomc = [e for e in data["events"] if e["kind"] == "fomc"]
    if fomc:
        last = fomc[-1]
        nodes["fed"] = {"type": "fed", "label": "연준", "title": last["title"], "date": last["happened"],
                        "source": last["source"], "url": last["url"]}  # fmt: skip
        own["fed"] = last["happened"]
    for ref, e in events.items():
        if e["kind"] == "news" and e["happened"] > asof - timedelta(days=NEWS_DAYS):
            nodes[ref] = {"type": "event", "label": e["title"], "date": e["happened"], "source": e["source"],
                          "url": e["url"], "quote": e["quote"], "via": e["via"]}  # fmt: skip
            own[ref] = e["happened"]

    # 점: 이야기(story.py). 이름은 가장 최근 줄(첫 줄이면 한 달 전 일이 제목이 된다), 날짜는 생긴 날, last는 마지막 줄의 날.
    # 크기 · 살아 있음은 그날까지 센 건수로 계산한 것
    stories = story.read(conn, asof)
    for s in stories:
        ref = f"story:{s['id']}"
        nodes[ref] = {"type": "story", "label": s["lines"][-1]["title"], "date": s["opened"], "last": s["hot"], "size": s["size"],
                      "peak": s["peak"], "n": s["n"], "base": s["base"], "tickers": s["tickers"], "spark": s["spark"], "lines": s["lines"],
                      "source": story.SOURCE, "url": story.SOURCE_URL}  # fmt: skip
        own[ref] = s["hot"]

    # 점: 공시를 받은 회사(그날까지 공시가 하나라도 있는 회사). 끝나지 않은 계획이 있으면 표시
    planned = {
        r["cik"]
        for r in conn.execute(
            "SELECT cik FROM trade_plan WHERE created <= %s AND (closed IS NULL OR closed > %s)", (asof, asof)
        )
    }
    for r in conn.execute(
        "SELECT c.cik, c.ticker, c.name, max(f.filed) AS filed FROM company c JOIN filing_company fc USING (cik) "
        "JOIN filing f USING (accession) WHERE f.filed <= %s GROUP BY c.cik, c.ticker, c.name ORDER BY c.cik",
        (asof,),
    ).fetchall():
        ref = f"company:{r['cik']}"
        nodes[ref] = {"type": "company", "label": r["ticker"] or r["name"], "name": r["name"],
                      "plan": r["cik"] in planned, "date": r["filed"]}  # fmt: skip
        own[ref] = r["filed"]

    def end(ref: str) -> str | None:
        """주장의 끝을 그래프의 점으로: 연준 결정 · 연준법은 연준 점, 물가 발표는 소비자물가 점. 그래프에 없는 점이면 None."""
        if ref in events and events[ref]["kind"] in ("fomc", "law"):
            ref = "fed"
        elif ref in events and events[ref]["kind"] == "cpi":
            ref = "series:cpi"
        return ref if ref in nodes else None

    links: dict[tuple, dict] = {}

    def link(a, b, kind, strength, weight, stated, quote, verified, source, url, **more):
        if a and b and a != b and weight > links.get((a, b, kind), {"pull": 0})["pull"]:
            links[(a, b, kind)] = {"from": a, "to": b, "kind": kind, "strength": strength, "pull": round(weight, 3),
                                   "stated": stated, "quote": quote, "verified": verified, "source": source,
                                   "url": url, **more}  # fmt: skip

    # 선: 연준. 그날 기준 가장 최근에 읽은 성명이 말하는 것만 살아 있다
    read_one = conn.execute(
        "SELECT url FROM event WHERE kind = 'fomc' AND read_at IS NOT NULL AND happened <= %s "
        "ORDER BY happened DESC LIMIT 1",
        (asof,),
    ).fetchone()
    statements = {e["url"] for e in fomc}
    for c in data["claims"]:
        strength = c["strength"] or (1 if c["kind"] == "mention" else 2)
        if c["url"] == flow.LAW_URL:  # 연준법: 법이 바뀌지 않는 한 늘 살아 있고 흐려지지 않는다
            link(end(c["from"]), end(c["to"]), "law", strength, strength, c["stated"], c["quote"], True,
                 c["source"], c["url"])  # fmt: skip
        elif c["url"] in statements:
            if read_one and c["url"] == read_one["url"]:
                link(end(c["from"]), end(c["to"]), "fed", strength, strength, c["stated"], c["quote"], True,
                     c["source"], c["url"])  # fmt: skip
        else:  # 기사 · 사건 목록의 선: 1년에 걸쳐 흐려진다(손으로 넣은 것은 원문과 대조하지 않았다: verified False)
            fade = max(FADE_FLOOR, 1 - (asof - c["stated"]).days / FADE_DAYS)
            link(end(c["from"]), end(c["to"]), "article", strength, strength * fade, c["stated"], c["quote"],
                 c["verified"], c["source"], c["url"])  # fmt: skip
    # 선이 없는 뉴스 사건은 LOOSE_DAYS만 남는다
    tied = {x for a, b, _ in links for x in (a, b)}
    for ref in [r for r, n in nodes.items() if n["type"] == "event"]:
        if ref not in tied and nodes[ref]["date"] <= asof - timedelta(days=LOOSE_DAYS):
            del nodes[ref]

    # 선: 이야기. 낱말이 지표의 이름이거나, 제목에 이름이 나온 회사일 때만. 인용문은 그 낱말이 든 제목(없으면 마지막 줄).
    # 그래프에 없는 회사(공시를 받지 않은 상장사)는 그 이야기가 살아 있는 동안만 작은 점(listed)으로 선다
    for s in stories:
        ref = f"story:{s['id']}"
        ends = [(to, sorted(words & set(s["terms"]))) for to, words in STORY_WORDS.items()]
        for cik, ticker in zip(s["ciks"], s["tickers"], strict=True):
            to = f"company:{cik}" if f"company:{cik}" in nodes else f"listed:{cik}"
            nodes.setdefault(to, {"type": "listed", "label": ticker})
            ends.append((to, [ticker]))
        for to, match in ends:
            if not match or not end(to):
                continue
            said = match if to in STORY_WORDS else [nodes[to].get("name", s["lead"]).split()[0].lower()]
            x = ([x for x in s["lines"] if any(w in x["headline"].lower() for w in said)] or s["lines"])[-1]
            link(ref, to, "story", 1, 1, x["day"], x["headline"], True, x["source"], x["url"], match=match[0])
        # 지금 이야기: 지난 7일 안에 새 소식이 붙었거나 낱말이 평소의 LOUD배 이상. 조용해진 이야기는 30일 동안 남아도 화면이 접는다
        nodes[ref]["now"] = s["hot"] > asof - timedelta(days=WEEK) or s["peak"] >= LOUD
        # 움직인 이야기: 지난 7일 제목이 있고(peak > 0), 이어진 일간 지표 중 7일 움직임이 가장 큰 것(원인이라고 잇지 않는다)
        moved = max(((nodes[to]["week"]["move"], to) for to, match in ends
                     if match and to.startswith("series:") and to in nodes and nodes[to].get("week")), default=(0.0, None))  # fmt: skip
        nodes[ref]["moved"], nodes[ref]["moved_by"] = moved if s["peak"] > 0 else (0.0, None)
        nodes[ref]["top"] = nodes[ref]["now"] and s["peak"] > 0 and moved[0] >= MOVED

    # 선: 10-K. 회사마다 그날 기준 가장 최근 10-K에서 뽑은 것만
    for table in ("relation", "exposure"):
        rows = conn.execute(
            f"SELECT t.*, f.filed, f.document FROM {table} t JOIN filing f USING (accession) "
            f"WHERE f.filed <= %s AND f.filed = (SELECT max(f2.filed) FROM {table} t2 JOIN filing f2 USING (accession) "
            "WHERE t2.cik = t.cik AND f2.filed <= %s) ORDER BY t.cik, f.filed",
            (asof, asof),
        ).fetchall()
        if table == "exposure":
            for r in rows:
                word = EXPOSURE_WORDS.get(r["series_id"])
                if word and not word.search(r["quote"]):
                    continue  # 인용에 그 지표 낱말이 없으면 숨긴다(DB 줄은 그대로)
                link(end("series:" + r["series_id"]), end(f"company:{r['cik']}"), "exposure", r["strength"],
                     r["strength"], r["filed"], r["quote"], True, "10-K",
                     archive_url(r["cik"], r["accession"], r["document"]))  # fmt: skip
            continue
        latest: dict[tuple, dict] = {}  # 고객마다 가장 최근 회계연도 한 줄
        # 이름 없는 고객은 비중으로만 구분돼 해마다 다른 점이 된다(10-K 하나에 3년치) → 그 회사의 가장 최근 회계연도 것만
        newest = {}
        for r in rows:
            if not r["object_cik"] and not r["object_name"]:
                newest[r["cik"]] = max(newest.get(r["cik"], 0), r["fiscal_year"])
        for r in rows:
            if not r["object_cik"] and not r["object_name"] and r["fiscal_year"] < newest[r["cik"]]:
                continue
            who = f"company:{r['object_cik']}" if r["object_cik"] else f"name:{r['object_name']}" if r["object_name"] \
                else f"anon:{r['cik']}:{r['share']}"  # fmt: skip
            if (r["cik"], who) not in latest or r["fiscal_year"] > latest[(r["cik"], who)]["fiscal_year"]:
                latest[(r["cik"], who)] = r
        names = {r["cik"]: r for r in conn.execute("SELECT cik, ticker, name FROM company").fetchall()}
        for (cik, who), r in latest.items():
            if who not in nodes:
                c = names.get(r["object_cik"])
                label = (c["ticker"] or c["name"]) if c else r["object_name"] or "이름 미공개 고객"
                nodes[who] = {"type": "customer", "label": label, "name": c["name"] if c else r["object_name"]}
            link(who, end(f"company:{cik}"), "customer", 3, 3, r["filed"], r["quote"], True, "10-K",
                 archive_url(cik, r["accession"], r["document"]), share=r["share"], fiscal_year=r["fiscal_year"])  # fmt: skip

    # 점과 선: 회사 공시 속보(8-K). 그날 기준 최근 FILING_DAYS일 것만, 낸 회사 곁에
    for r in conn.execute(
        "SELECT f.accession, f.filed, f.items, f.document, fc.cik, c.ticker, c.name FROM filing f "
        "JOIN filing_company fc USING (accession) JOIN company c USING (cik) "
        "WHERE f.form = '8-K' AND f.filed <= %s AND f.filed > %s ORDER BY f.filed, f.accession, fc.cik",
        (asof, asof - timedelta(days=FILING_DAYS)),
    ).fetchall():
        company = f"company:{r['cik']}"
        if company not in nodes or not set(r["items"]) - FILING_SKIP:
            continue
        what = next((v for k, v in FILING_ITEMS.items() if k in r["items"]), "기타 중요 사건")
        ref, url = f"filing:{r['accession']}", archive_url(r["cik"], r["accession"], r["document"])
        nodes[ref] = {"type": "filing", "label": f"{r['ticker'] or r['name']} {what}", "date": r["filed"],
                      "source": "8-K", "url": url}  # fmt: skip
        own[ref] = r["filed"]
        link(ref, company, "filing", 1, 1, r["filed"], None, True, "8-K", url)

    # 날짜 막대의 왼쪽 끝: 지표 값이 있는 첫날(그 앞은 그릴 것이 없다)
    oldest = conn.execute("SELECT min(known) AS d FROM observation").fetchone()["d"]

    # 점수
    out_links = sorted(links.values(), key=lambda x: (x["from"], x["to"], x["kind"]))
    for ref, n in nodes.items():
        mine = [x for x in out_links if ref in (x["from"], x["to"])]
        connected = min(1.0, sum(x["pull"] for x in mine) / FULL_WEIGHT)
        if n["type"] == "indicator":
            move = _move(points[ref[7:]], asof - timedelta(days=SPAN), asof, asof)
        elif n["type"] == "fed":
            move = _move(points.get("policy", []), asof - timedelta(days=SPAN), asof, asof)
        elif n["type"] == "event":  # 사건: 이어진 지표가 사건 뒤 SPAN일 안에 움직인 폭
            day = n["date"]
            move = max(
                (_move(points[x["to"][7:]], day - timedelta(days=1), min(asof, day + timedelta(days=SPAN)), asof)
                 for x in mine if x["from"] == ref and x["to"].startswith("series:")),
                default=0.0,
            )  # fmt: skip
        elif n["type"] == "story":
            move = min(1.0, n["size"] / BIG_STORY)
        else:
            move = 0.0  # 회사 · 고객 · 공시: 가격을 다루지 않는다
        facts = [x["stated"] for x in mine] + ([own[ref]] if ref in own else [])
        recent = max(0.0, 1 - (asof - max(facts)).days / RECENT_DAYS) if facts else 0.0
        n["parts"] = {"links": round(connected, 3), "move": round(move, 3), "recent": round(recent, 3)}
        n["score"] = round((connected + move + recent) / 3, 3)
    soon = conn.execute(
        "SELECT kind, day, title, url FROM upcoming WHERE day >= %s AND day <= %s ORDER BY day, kind",
        (asof, asof + timedelta(days=SOON)),
    ).fetchall()
    return {
        "asof": asof, "first": max(VIEW_START, oldest or VIEW_START), "last": today,
        "nodes": [{"id": ref, **n} for ref, n in nodes.items()],
        "links": out_links,
        "upcoming": [dict(r) for r in soon],
    }  # fmt: skip

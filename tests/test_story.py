"""마일스톤 8-가: 이야기 노드(수용 기준 2~8). Postgres(ONTO_TEST_DSN)가 필요하다.
제목은 지어낸 것이다: 날마다 바탕 제목 6건("Markets steady …")이 있고, 그 위에 시험할 낱말을 얹는다. 네트워크와 AI는 가짜."""

import json
from datetime import date, datetime, time, timedelta

from onto import graph, story

D0 = date(2026, 10, 1)
OUTLETS = ["cnbc.com", "bbc.com", "fortune.com", "axios.com", "qz.com"]


def day(i: int) -> date:
    return D0 + timedelta(days=i)


def titles(phrase: str, n: int, outlets: list[str] = OUTLETS) -> list[tuple[str, str, str]]:
    """phrase가 든 제목 n건. 제목마다 한 번만 나오는 낱말(xa, xb …)을 붙여 서로 다르게 한다."""
    tag = phrase.lower().replace(" ", "")
    return [
        (outlets[i % len(outlets)], f"{phrase} x{tag}{chr(97 + i // 26)}{chr(97 + i % 26)}", f"https://{outlets[i % len(outlets)]}/{tag}/{i}")
        for i in range(n)
    ]  # fmt: skip


class Feed:
    """read(day)의 가짜: 정해 둔 날의 제목 + 바탕 제목. 부른 날을 적어 둔다."""

    def __init__(self, extra: dict[int, list]):
        self.extra, self.calls = extra, []

    def __call__(self, when: date):
        self.calls.append(when)
        return titles("Markets steady", 6) + self.extra.get((when - D0).days, [])


def fake_llm(same: bool = True, new: bool = True, more=(), tie=lambda prompt: [], one: bool = True):
    """같은 이야기인지 물으면 same(새 사실이 있는지는 new)을, 한 사건인지 물으면 one을,
    한 줄을 물으면 "한 줄: 첫 제목"과 more(더 고른 번호)를, 지표를 물으면 tie(prompt)를 답한다.
    받은 프롬프트는 .asked · .ones · .lines · .ties에 남는다."""

    def llm(prompt: str) -> str:
        if "Group A" in prompt:
            llm.asked.append(prompt)
            return json.dumps({"same": same, "new": new, "p": 0.97 if same else 0.08})
        if '"one"' in prompt:
            llm.ones.append(prompt)
            return json.dumps({"one": one, "p": 0.9})
        if '"ties"' in prompt:
            llm.ties.append(prompt)
            return json.dumps({"ties": tie(prompt)})
        llm.lines.append(prompt)
        return json.dumps({"title": "한 줄: " + prompt.split("\n1. ", 1)[1].split("\n")[0], "more": list(more)})

    llm.asked, llm.ones, llm.lines, llm.ties, llm.model = [], [], [], [], "fake"
    return llm


def stories(db) -> list[dict]:
    return db.execute("SELECT * FROM story ORDER BY id").fetchall()


def test_2_only_words_that_really_spike_across_outlets_become_stories(db):
    feed = Feed({
        6: titles("Coreweave", 15)  # 15건 · 평소 4건 이하 · 매체 5곳 → 후보
        + titles("Takeaways", 14, ["fool.com"]) + titles("Takeaways", 1)  # 한 매체가 대부분인 틀 문구
        + titles("November", 15)  # 달 이름
        + titles("Jackdaw", 9)  # 10건이 안 됨
        + titles("Sofi", 15, ["cnbc.com", "bbc.com"])  # 매체 두 곳뿐
        + titles("Caine", 15, ["bbc.com", "theguardian.com", "cnn.com", "nytimes.com", "cnbc.com"])  # 제목의 80%가 종합 매체
        + titles("Markets", 6),  # 평소 6건 → 12건: 2.5배가 안 됨
    })  # fmt: skip
    n = story.sync(db, feed, fake_llm(), day(7), since=D0)
    assert n == {"days": 7, "stories": 1, "lines": 0, "asked": 0, "dropped": 0}
    assert [(s["lead"], s["opened"], s["base"]) for s in stories(db)] == [("coreweave", day(6), 4)]
    assert db.execute("SELECT n FROM term_day WHERE term = 'coreweave' AND day = %s", (day(6),)).fetchone()["n"] == 15
    assert not db.execute("SELECT 1 FROM term_day WHERE n < 5").fetchall()  # 5건 이상만 적는다


def test_3_4_words_sharing_titles_are_one_story_with_a_fixed_normal_and_five_a_day(db):
    base = {i: titles("Anthropic", 6) for i in range(6)}
    feed = Feed({
        **base,
        6: titles("Encryption Bitcoin", 10) + titles("Encryption", 5) + titles("Bitcoin", 5)  # 제목의 2/3를 공유
        + titles("Anthropic", 30)  # 평소 6건 → 30건
        + titles("Alpha", 19) + titles("Bravo", 18) + titles("Charlie", 17) + titles("Delta", 16) + titles("Echo", 15),
    })  # fmt: skip
    llm = fake_llm()
    assert story.sync(db, feed, llm, day(7), since=D0)["stories"] == 5  # 일곱 묶음 중 제목 많은 순으로 다섯
    rows = stories(db)
    assert [s["lead"] for s in rows] == ["anthropic", "encryption", "alpha", "bravo", "charlie"]
    assert rows[0]["base"] == 6 and {"encryption", "bitcoin", "encryption bitcoin"} <= set(rows[1]["terms"])
    lines = db.execute("SELECT * FROM story_line ORDER BY story_id").fetchall()
    assert len(lines) == 5 and len(llm.lines) == 5 and not llm.asked  # 이야기마다 한 줄, 겹치는 제목이 없어 묻지 않음
    first = lines[0]
    assert first["title"].startswith("한 줄: Anthropic") and first["headline"].startswith("Anthropic x")
    assert first["url"].startswith("https://") and first["n"] == 30 and first["p"] is None
    assert first["extracted_by"] == "fake" and first["source"] in OUTLETS


def continuing(same: bool):
    feed = Feed({6: titles("Coreweave", 15), 7: titles("Coreweave", 16), 8: titles("Coreweave", 8),
                 9: titles("Coreweave", 30)})  # fmt: skip
    return feed, fake_llm(same)


def test_5_a_new_spike_adds_a_line_when_the_model_says_same_story(db):
    feed, llm = continuing(True)
    story.sync(db, feed, llm, day(9), since=D0)  # 06 생김, 07 · 08은 높지만 다시 튀지 않음
    assert len(llm.lines) == 1 and llm.asked == []  # 튀지 않은 날에는 AI를 부르지 않는다
    assert story.sync(db, feed, llm, day(10), since=D0) == {
        "days": 1,
        "stories": 0,
        "lines": 1,
        "asked": 1,
        "dropped": 0,
    }
    assert len(stories(db)) == 1
    lines = db.execute("SELECT day, n, p FROM story_line ORDER BY day").fetchall()
    assert [(r["day"], r["n"], r["p"] and float(r["p"])) for r in lines] == [(day(6), 15, None), (day(9), 30, 0.97)]
    assert "Coreweave x" in llm.asked[0].split("Group B:")[0] and "Coreweave x" in llm.asked[0].split("Group B:")[1]


def test_5_a_new_spike_opens_a_new_story_when_the_model_says_different(db):
    feed, llm = continuing(False)
    assert story.sync(db, feed, llm, day(10), since=D0) == {
        "days": 10,
        "stories": 2,
        "lines": 0,
        "asked": 1,
        "dropped": 0,
    }
    old, new = stories(db)
    assert (old["closed"], new["opened"], new["closed"], new["base"]) == (day(9), day(9), None, old["base"])
    assert [s["id"] for s in story.read(db, day(8))] == [old["id"]]  # 그 전날로 보면 옛 이야기
    assert [s["id"] for s in story.read(db, day(9))] == [new["id"]]


def test_5_a_new_spike_is_shown_by_what_most_of_todays_titles_say(db):
    """로드스터 이야기의 tesla가 다시 튄 날 제목 30건 중 28건이 합병이다. 옛 낱말(roadster)이 든 두 건을 앞세우지 않는다."""
    feed = Feed({6: titles("Tesla Roadster", 15), 9: titles("Tesla Roadster", 2) + titles("Tesla Spacex Merger", 28)})
    llm = fake_llm(False)
    assert story.sync(db, feed, llm, day(10), since=D0)["stories"] == 2
    a, b = llm.asked[0].split("Group B:")
    assert "Roadster" in a and "Roadster" not in b and b.count("Tesla Spacex Merger") == 3
    assert "spacex merger" in stories(db)[1]["terms"] and "roadster" not in stories(db)[1]["terms"]


def test_4_a_cluster_that_is_not_one_event_is_dropped_by_the_judge(db):
    feed = Feed({6: titles("Coreweave", 15) + titles("Play", 15)})
    asked = []

    def judge(prompt: str) -> str:
        asked.append(prompt)
        return (
            "It is hard to say." if len(asked) == 1 else json.dumps({"one": "Coreweave" in prompt})
        )  # 글로 답하면 다시 묻는다

    n = story.sync(db, feed, fake_llm(), day(7), since=D0, judge=judge)
    ones = [p for p in asked if '"one"' in p]  # judge는 지표 고르기도 받는다
    assert (n["stories"], n["dropped"], len(ones)) == (1, 1, 3) and [s["lead"] for s in stories(db)] == ["coreweave"]


def test_an_answer_with_reasoning_or_two_json_objects_is_read_by_its_last_one():
    answer = 'Two of {five} fit. {"one": false}  {"one": true, "p": 0.7}'
    assert story._ask(lambda prompt: answer, "") == {"one": True, "p": 0.7}


def sharing_a_word(same: bool):
    """'anthropic ipo' 이야기가 생긴 다음 날 'anthropic debut'가 튄다. 두 낱말 묶음만 튀게 낱말 하나씩은 날마다 흔하다."""
    usual = titles("Anthropic", 16) + titles("Ipo", 16) + titles("Debut", 16)
    feed = Feed({**dict.fromkeys(range(6), usual), 6: usual + titles("Anthropic Ipo", 15),
                 7: usual + titles("Anthropic Debut", 15)})  # fmt: skip
    return feed, fake_llm(same)


def test_5_a_cluster_sharing_a_word_with_a_story_joins_it_when_the_model_says_so(db):
    feed, llm = sharing_a_word(True)
    n = story.sync(db, feed, llm, day(8), since=D0)
    assert (n["stories"], n["lines"], n["asked"]) == (1, 1, 1)
    (only,) = stories(db)
    assert only["lead"] == "anthropic ipo" and only["terms"] == ["anthropic ipo", "anthropic debut"]
    assert (
        "Anthropic Ipo x" in llm.asked[0].split("Group B:")[0]
        and "Anthropic Debut x" in llm.asked[0].split("Group B:")[1]
    )


def test_5_a_cluster_sharing_a_word_opens_its_own_story_when_the_model_says_different(db):
    feed, llm = sharing_a_word(False)
    assert story.sync(db, feed, llm, day(8), since=D0)["stories"] == 2
    assert [(s["lead"], s["closed"]) for s in stories(db)] == [("anthropic ipo", None), ("anthropic debut", None)]


def test_5_a_cluster_whose_titles_carry_a_storys_words_is_asked_too(db):
    """전날 'midterm elections' 이야기, 오늘 'democrats sweep' 묶음: 낱말은 안 겹치지만 제목마다 midterm elections가 있다."""
    feed = Feed({6: titles("Midterm Elections", 15), 7: titles("Democrats Sweep in Midterm Elections", 15)})
    llm = fake_llm(True)
    n = story.sync(db, feed, llm, day(8), since=D0)
    assert (n["stories"], n["lines"], n["asked"]) == (1, 1, 1)
    assert {"midterm elections", "democrats sweep"} <= set(stories(db)[0]["terms"])


def test_6_7_a_story_exists_only_between_its_first_day_and_thirty_days_after_its_last_line(db):
    feed = Feed({6: titles("Coreweave", 15), 7: titles("Coreweave", 20), 8: titles("Coreweave", 6)})
    llm = fake_llm()
    story.sync(db, feed, llm, day(9), since=D0)
    calls, prompts = len(feed.calls), len(llm.lines)
    again = story.sync(db, feed, llm, day(9), since=D0)  # 두 번 돌려도 늘지 않고, 받지도 묻지도 않는다
    assert again == {"days": 0, "stories": 0, "lines": 0, "asked": 0, "dropped": 0}
    assert len(feed.calls) == calls and len(llm.lines) == prompts and len(stories(db)) == 1

    def node(asof: date):
        g = graph.read(db, asof, today=date(2026, 12, 31))
        return next((x for x in g["nodes"] if x["type"] == "story"), None)

    assert node(day(5)) is None  # 생기기 전
    at7, at8 = node(day(7)), node(day(8))
    assert (at7["n"], at7["size"], at7["base"]) == (20, 4.0, 4)  # 크기 = 20 ÷ (4 + 1)
    assert (at8["n"], at8["size"]) == (6, 1.2) and at7["label"] == at8["label"] == at7["lines"][-1]["title"]
    assert at7["source"] == "GDELT" and at7["lines"][0]["url"].startswith("https://") and at7["spark"][-1][1] == 20
    # 마지막 줄은 06(생긴 날). 07의 20건은 높지만 다시 튄 것(직전 3일 최대의 1.5배)이 아니라 줄이 없다
    assert node(day(6) + timedelta(days=29)) is not None and node(day(6) + timedelta(days=30)) is None


def test_6_a_faded_story_stays_gone_when_its_word_spikes_again(db):
    """다음 달 CPI: 30일 넘게 조용하던 낱말이 다시 튀면 새 이야기다. 옛 이야기가 되살아나 둘이 함께 살지 않는다."""
    feed = Feed({6: titles("Cpi", 15), 46: titles("Cpi", 20), 47: titles("Cpi", 6), 48: titles("Cpi", 40)})
    assert story.sync(db, feed, fake_llm(), day(49), since=D0)["stories"] == 2
    old, new = stories(db)
    assert (old["opened"], new["opened"]) == (day(6), day(46)) and old["closed"] is not None and new["closed"] is None
    assert [s["id"] for s in story.read(db, day(48))] == [new["id"]] and [s["id"] for s in story.read(db, day(20))] == [
        old["id"]
    ]
    assert (
        db.execute("SELECT count(*) AS n FROM story_line WHERE story_id = %s", (new["id"],)).fetchone()["n"] == 2
    )  # 48일의 다시 튐


def test_8_a_word_that_is_a_listed_company_tags_the_story(db):
    names = story.company_names({
        "0": {"cik_str": 1769628, "ticker": "CRWV", "title": "CoreWeave, Inc."},
        "1": {"cik_str": 27419, "ticker": "TGT", "title": "TARGET CORP"},
        "2": {"cik_str": 70858, "ticker": "BAC", "title": "BANK OF AMERICA CORP /DE/"},
        "3": {"cik_str": 1120193, "ticker": "NDAQ", "title": "NASDAQ, INC."},
        "4": {"cik_str": 2130357, "ticker": "ANT", "title": "Anthropic, PBC"},
    })  # fmt: skip
    # 세 낱말 이름은 맞추지 않는다. nasdaq은 제목에서 거래소 표시("NASDAQ:CRWV")로 쓰여서 뺀다.
    # PBC(공익법인)도 꼬리말: 빼지 않으면 "anthropic pbc"라 제목의 Anthropic에 ANT가 안 붙었다
    assert names == {"coreweave": (1769628, "CRWV"), "target": (27419, "TGT"), "anthropic": (2130357, "ANT")}
    feed = Feed({6: titles("Coreweave", 15) + titles("price target", 15)})  # 소문자 target은 회사가 아니다
    story.sync(db, feed, fake_llm(), day(7), since=D0, names=names)
    found = {s["terms"][0]: (s["ciks"], s["tickers"]) for s in stories(db)}
    assert found == {"coreweave": ([1769628], ["CRWV"]), "price": ([], [])}


def test_8_a_big_company_named_in_most_of_the_titles_tags_the_story_though_its_name_does_not_spike(db):
    """늘 기사가 많은 회사는 이름이 튀지 않아 묶인 낱말에 없다. 그날 이야기 제목의 절반 이상에 이름이 나오면 붙인다."""
    names = {"nvidia": (1045810, "NVDA"), "intel": (50863, "INTC")}
    usual = {i: titles("Nvidia", 12) for i in range(6)}  # 평소에도 12건
    feed = Feed({**usual, 6: titles("Nvidia Huang", 15) + titles("Huang Intel", 5)})  # 20건 중 nvidia 15건, intel 5건
    story.sync(db, feed, fake_llm(), day(7), since=D0, names=names)
    [s] = stories(db)
    assert "nvidia" not in s["terms"] and (s["lead"], s["ciks"], s["tickers"]) == ("huang", [1045810], ["NVDA"])


def test_8_retag_gives_older_stories_their_company_by_reading_their_days_again(db):
    """회사 붙이기 규칙(12-06)보다 먼저 만든 이야기: 줄이 붙은 날의 제목을 다시 읽어 같은 규칙으로 붙인다. AI는 부르지 않는다."""
    names = {"nvidia": (1045810, "NVDA"), "intel": (50863, "INTC")}
    feed = Feed(
        {**{i: titles("Nvidia", 12) for i in range(6)}, 6: titles("Nvidia Huang", 15) + titles("Huang Intel", 5)}
    )
    story.sync(db, feed, fake_llm(), day(7), since=D0, names=None)  # 회사 목록 없이 만든 이야기 = 규칙 전
    assert stories(db)[0]["ciks"] == []
    feed.calls.clear()
    assert story.retag(db, feed, names, since=D0) == 1
    assert feed.calls == [day(6)]  # 줄이 붙은 날만 다시 읽는다
    assert (stories(db)[0]["ciks"], stories(db)[0]["tickers"]) == ([1045810], ["NVDA"])
    assert story.retag(db, feed, names, since=D0) == 0  # 다시 돌려도 같은 회사를 또 붙이지 않는다


def story_links(db, asof: date) -> list[tuple]:
    g = graph.read(db, asof, today=date(2026, 12, 31))
    return [(x["to"], x.get("match"), x["quote"][:9], x["url"][:8]) for x in g["links"] if x["kind"] == "story"]


def test_8b_a_story_is_tied_to_an_indicator_only_when_the_judge_picks_a_headline(db):
    """12-07 수용 2: 'Bitcoin' 줄의 제목을 AI가 비트코인 값을 말한다고 고르면 선(인용 = 그 제목). 'Crypto' 줄은 AI가 아무것도
    고르지 않아 제목에 crypto가 있어도 선이 없다. 목록에 없는 점 · 범위 밖 번호는 버린다."""
    db.execute(
        "INSERT INTO series (id, name, unit, source, url) VALUES ('btc', '비트코인', '달러', 'Coinbase', 'https://x');"
        "INSERT INTO observation (series_id, period, value, known) VALUES ('btc', '2026-09-01', 72000, '2026-09-01')"
    )

    def tie(prompt: str) -> list[dict]:
        if "1. Bitcoin" not in prompt:
            return []
        return [{"id": "series:btc", "headline": 1}, {"id": "series:nope", "headline": 1}, {"id": "fed", "headline": 2}]

    llm = fake_llm(tie=tie)
    story.sync(db, Feed({6: titles("Bitcoin", 15) + titles("Crypto", 15)}), llm, day(7), since=D0)
    assert len(llm.ties) == 2 and all("series:btc: the price of bitcoin" in p for p in llm.ties)
    assert story_links(db, day(6)) == [("series:btc", None, "Bitcoin x", "https://")]
    tied = db.execute(
        "SELECT s.lead, l.tied FROM story_line l JOIN story s ON s.id = l.story_id ORDER BY s.lead"
    ).fetchall()
    assert [(r["lead"], r["tied"]) for r in tied] == [("bitcoin", {"series:btc": 0}), ("crypto", {})]
    assert story_links(db, day(5)) == [] and story_links(db, day(6) + timedelta(days=30)) == []


def test_12_07_a_line_keeps_at_most_two_more_headlines_that_the_model_numbers(db):
    """12-07 수용 5: 대표 제목 + AI가 번호로 고른 제목 최대 2개. 1(대표) · 범위 밖 · 숫자 아닌 번호 · 겹친 번호는 버린다."""
    llm = fake_llm(more=[2, 1, 99, 2, "3", True, 3, 4])
    story.sync(db, Feed({6: titles("Coreweave", 15)}), llm, day(7), since=D0)
    assert "12. Coreweave" in llm.lines[0] and "13. " not in llm.lines[0]  # AI에게는 제목 12개를 보인다
    (line,) = db.execute("SELECT headline, more FROM story_line").fetchall()
    heads = [line["headline"]] + [m["headline"] for m in line["more"]]
    assert len(heads) == 3 == len(set(heads)) and all(set(m) == {"headline", "source", "url"} for m in line["more"])
    assert "3. Coreweave" in llm.ties[0] and "4. " not in llm.ties[0]  # 지표는 줄에 남은 제목 셋 중에서 고른다


def quiet_day():
    """06에 'quantum encryption' · 'bitcoin quantum' 이야기. 07엔 대표 낱말 quantum이 없지만 이야기 낱말 둘이 든 제목이 12건
    (bitcoin + encryption 6건, NSA의 quantum-safe + encryption 6건). 08엔 bitcoin만 든 제목 30건."""
    return Feed({
        6: titles("Quantum Encryption", 10) + titles("Bitcoin Quantum", 10),
        7: titles("Bitcoin falls on encryption fears", 6) + titles("NSA urges quantum-safe encryption", 6),
        8: titles("Bitcoin", 30),
    })  # fmt: skip


def test_12_07_a_story_goes_on_without_a_respike_when_titles_carry_two_of_its_words(db):
    """12-07 수용 4: 다시 튀지 않아도 이야기 낱말 2개 이상이 든 제목이 10건 이상이면 묻고, 예면 줄이 붙는다. 낱말 하나만 든 제목은 세지 않는다."""
    llm = fake_llm()
    n = story.sync(db, quiet_day(), llm, day(9), since=D0)
    assert (n["stories"], n["lines"], n["asked"]) == (1, 1, 1)  # 07에만 묻는다(08의 bitcoin 30건은 낱말 하나)
    # 12건에는 NSA 제목 6건도 든다: 붙임표 낱말 quantum-safe의 quantum을 세지 않으면 6건뿐이라 묻지 않는다
    assert "Bitcoin falls on encryption fears" in llm.asked[0].split("Group B:")[1]
    lines = db.execute("SELECT day, n, p FROM story_line ORDER BY day").fetchall()
    assert [(r["day"], r["n"], float(r["p"]) if r["p"] else None) for r in lines] == [
        (day(6), 20, None),
        (day(7), 0, 0.97),
    ]


def test_12_07_no_line_when_the_model_finds_no_new_fact(db):
    llm = fake_llm(new=False)
    assert story.sync(db, quiet_day(), llm, day(9), since=D0)["lines"] == 0 and len(llm.asked) == 1


def test_12_07_recheck_fills_quiet_days_and_empty_fields_once(db):
    """12-07 수용 6: 다시 보기는 줄이 없는 날에 새 규칙으로 줄을 붙이고, 규칙 전 줄의 빈 칸(더 고른 제목 · 지표 판정)만 채운다.
    두 번 돌려도 줄이 늘지 않고, 새 이야기를 열지 않는다."""
    feed = quiet_day()
    story.sync(db, feed, fake_llm(new=False), day(9), since=D0)  # 07에 새 사실이 없다고 답한 날 = 규칙 전처럼 줄이 없다
    db.execute("UPDATE story_line SET more = NULL, tied = NULL")  # 규칙 전에 만든 줄
    llm = fake_llm(tie=lambda prompt: [{"id": "series:btc", "headline": 1}])
    assert story.recheck(db, feed, llm, llm, day(9)) == {"days": 3, "lines": 1, "more": 1, "tied": 1, "asked": 1}
    again = story.recheck(db, feed, llm, llm, day(9))
    assert (again["lines"], again["more"], again["tied"]) == (0, 0, 0) and len(stories(db)) == 1
    lines = db.execute("SELECT day, more, tied FROM story_line ORDER BY day").fetchall()
    assert [(r["day"], r["more"], r["tied"]) for r in lines] == [
        (day(6), [], {"series:btc": 0}),
        (day(7), [], {"series:btc": 0}),
    ]


def test_8b_a_story_is_tied_to_its_company_and_an_unfiled_one_stands_as_a_small_dot(db):
    """8-나 4: 이야기에 붙은 회사가 공시를 받은 회사면 그 점으로, 아니면 이야기가 살아 있는 동안만 서는 작은 점(listed)으로 잇는다."""
    names = {"coreweave": (1769628, "CRWV"), "sofi": (1818874, "SOFI")}
    db.execute(
        "INSERT INTO company VALUES (1769628, 'CRWV', 'CoreWeave, Inc.'), (1818874, 'SOFI', 'SoFi Technologies');"
        "INSERT INTO filing (accession, form, filed, document) VALUES ('0000000000-26-000009', '10-K', '2026-03-01', 'a.htm');"
        "INSERT INTO filing_company (accession, cik) VALUES ('0000000000-26-000009', 1769628)"
    )
    story.sync(db, Feed({6: titles("Coreweave", 15) + titles("Sofi", 15)}), fake_llm(), day(7), since=D0, names=names)
    assert story_links(db, day(6)) == [
        ("company:1769628", "CRWV", "Coreweave", "https://"),
        ("listed:1818874", "SOFI", "Sofi xsof", "https://"),
    ]
    listed = lambda asof: [
        (n["id"], n["label"]) for n in graph.read(db, asof, today=date(2026, 12, 31))["nodes"] if n["type"] == "listed"
    ]
    assert listed(day(6)) == [("listed:1818874", "SOFI")] and listed(day(6) + timedelta(days=30)) == []


def test_9_peak_is_the_biggest_day_of_the_last_week_not_today(db):
    """화면은 이야기를 peak(지난 7일 중 가장 크게 튄 날 ÷ 평소)로 줄 세운다. 나흘 전에 터진 일이 오늘 잦아들었다고 밀리지 않게."""
    feed = Feed({6: titles("Huang Nvidia", 15), 7: titles("Huang Nvidia", 8), 8: titles("Huang Nvidia", 6)})
    story.sync(db, feed, fake_llm(), day(9), since=D0)
    [s] = story.read(db, day(8))
    one = s["base"] + 1
    assert (s["n"], s["size"], s["peak"]) == (6, round(6 / one, 2), round(15 / one, 2))
    [s] = story.read(db, day(13))  # 7일 창(day 7 ~ 13)에 15건인 날(day 6)은 없다
    assert s["peak"] == round(8 / one, 2)


# 15분마다(2026-12-07 계획 A1~A6): 오늘(UTC) 지금까지의 제목으로 세고, UTC 자정 + 20분이 지난 첫 실행이 그날을 마감한다


def at(i: int, hour: int, minute: int = 0) -> datetime:
    """day(i)의 UTC 시각."""
    return datetime.combine(day(i), time(hour, minute))


class Minutes:
    """분 단위 가짜 GDELT. extra: {날: [(그날 몇 번째 분, 제목들)]}. 날마다 0분에 바탕 제목 6건.
    read(day)는 그날 모든 분의 제목, minutes(분들)는 분마다 제목(없는 분은 None = 404). 받은 분은 .fetched에 남는다."""

    def __init__(self, extra: dict[int, list[tuple[int, list]]]):
        self.extra, self.fetched = extra, []

    def _of(self, when: date) -> dict[int, list]:
        out = {0: titles("Markets steady", 6)}
        for m, rows in self.extra.get((when - D0).days, []):
            out[m] = out.get(m, []) + rows
        return out

    def __call__(self, when: date):
        return [r for _, rows in sorted(self._of(when).items()) for r in rows]

    def minutes(self, stamps: list[datetime]) -> dict:
        self.fetched += stamps
        return {t: self._of(t.date()).get(t.hour * 60 + t.minute) for t in stamps}


CW = titles("Coreweave", 45)


def coreweave_day() -> Minutes:
    """day 7(UTC): 01시 8건, 05시 7건, 10시 10건, 20시 15건, 23시 5건(하루 45건)."""
    return Minutes({7: [(60, CW[:8]), (300, CW[8:15]), (600, CW[15:25]), (1200, CW[25:40]), (1380, CW[40:])]})


def calls(llm) -> tuple:
    return tuple(len(x) for x in (llm.asked, llm.ones, llm.lines, llm.ties))


def partial(db, d: date) -> set:
    return {r["partial"] for r in db.execute("SELECT partial FROM term_day WHERE day = %s", (d,))}


def test_15m_a1_a_story_opens_from_todays_titles_so_far_and_the_day_stays_open(db):
    n = story.sync_now(db, coreweave_day(), fake_llm(), at(7, 6), since=D0)
    assert (n["days"], n["stories"]) == (7, 1)  # 0~6일은 마감, 7일은 06시까지의 15건으로 연다
    [s] = stories(db)
    assert (s["lead"], s["opened"]) == ("coreweave", day(7))
    assert [(r["day"], r["n"]) for r in db.execute("SELECT day, n FROM story_line")] == [(day(7), 15)]
    assert partial(db, day(7)) == {True} and partial(db, day(6)) == {False}


def test_15m_a2_running_again_the_same_day_adds_nothing_and_asks_nothing(db):
    feed, llm = coreweave_day(), fake_llm()
    story.sync_now(db, feed, llm, at(7, 6), since=D0)
    asked, first = calls(llm), list(feed.fetched)
    feed.fetched.clear()
    story.sync_now(db, feed, llm, at(7, 12), since=D0)
    assert calls(llm) == asked and len(stories(db)) == 1
    assert db.execute("SELECT count(*) AS c FROM story_line").fetchone()["c"] == 1
    assert db.execute("SELECT n FROM term_day WHERE term = 'coreweave' AND day = %s", (day(7),)).fetchone()["n"] == 25
    assert not set(feed.fetched) & {
        t for t in first if t < at(7, 5, 30)
    }  # 받은 분은 다시 받지 않는다(없던 분만 30분 동안 다시 본다)


def test_15m_a3_a_cluster_judged_not_one_event_is_not_asked_again_that_day(db):
    feed, llm = coreweave_day(), fake_llm(one=False)
    story.sync_now(db, feed, llm, at(7, 6), since=D0)
    story.sync_now(db, feed, llm, at(7, 12), since=D0)
    assert len(llm.ones) == 1 and stories(db) == []


def test_15m_a4_the_day_closes_after_midnight_with_its_full_count_and_its_line_rewritten(db):
    feed, llm = coreweave_day(), fake_llm()
    count = lambda: db.execute(
        "SELECT n, partial FROM term_day WHERE term = 'coreweave' AND day = %s", (day(7),)
    ).fetchone()  # fmt: skip
    story.sync_now(db, feed, llm, at(7, 6), since=D0)
    story.sync_now(db, feed, llm, at(7, 21, 55), since=D0)
    assert (count()["n"], count()["partial"]) == (40, True)  # 21:55에는 마감하지 않는다(23시 5건은 아직)
    story.sync_now(db, feed, llm, at(8, 0, 10), since=D0)
    assert count()["partial"] is True  # 자정 + 20분 전
    written = len(llm.lines)
    story.sync_now(db, feed, llm, at(8, 0, 25), since=D0)
    assert (count()["n"], count()["partial"]) == (45, False)
    assert [r["n"] for r in db.execute("SELECT n FROM story_line WHERE day = %s", (day(7),))] == [45]
    assert len(llm.lines) == written + 1  # 그날 줄 하나를 하루 전체 제목으로 다시 썼다
    assert partial(db, day(8)) == {True}  # 마감한 실행이 오늘 것도 센다


def test_15m_a5_daily_caps_count_every_run_of_the_day(db):
    early = titles("Alpha", 19) + titles("Bravo", 18) + titles("Charlie", 17)
    late = titles("Delta", 16) + titles("Echo", 15) + titles("Foxtrot", 14) + titles("Golf", 13)
    feed = Minutes({7: [(60, early), (600, late)]})
    assert story.sync_now(db, feed, fake_llm(), at(7, 6), since=D0)["stories"] == 3
    assert story.sync_now(db, feed, fake_llm(), at(7, 12), since=D0)["stories"] == 2  # 하루 MAX_NEW(5)에서 남은 둘
    assert [s["lead"] for s in stories(db)] == ["alpha", "bravo", "charlie", "delta", "echo"]


def test_15m_a5_a_day_that_used_up_its_asks_in_an_earlier_run_asks_no_more(db, monkeypatch):
    """06일 이야기 둘(양자 암호 · 칠레 리튬). 07일 01시에 양자 이야기 낱말 둘이 든 제목 12건, 10시에 리튬 이야기 낱말 둘이 든 제목 12건."""
    monkeypatch.setattr(story, "MAX_ASK", 1)
    feed = Minutes({
        6: [(0, titles("Quantum Encryption", 10) + titles("Bitcoin Quantum", 10)
                + titles("Lithium Mine", 10) + titles("Chile Lithium", 10))],
        7: [(60, titles("Bitcoin falls on encryption fears", 12)), (600, titles("Chile mine strike", 12))],
    })  # fmt: skip
    llm = fake_llm()
    story.sync_now(db, feed, llm, at(7, 6), since=D0)
    assert len(stories(db)) == 2 and len(llm.asked) == 1
    story.sync_now(db, feed, llm, at(7, 12), since=D0)
    assert len(llm.asked) == 1  # 앞선 실행에서 하루치(1번)를 다 물었다


def test_15m_a6_todays_story_shows_its_count_so_far_and_older_ones_keep_the_last_closed_day(db):
    feed = Minutes({6: [(0, titles("Huang Nvidia", 15))], 7: [(60, CW[:15] + titles("Huang Nvidia", 2))]})
    story.sync_now(db, feed, fake_llm(), at(7, 6), since=D0)
    shown = {s["lead"]: (s["n"], s["size"]) for s in story.read(db, day(7))}
    assert shown["coreweave"][0] == 15 and shown["coreweave"][1] > 0
    assert shown["nvidia"][0] == 15  # 어제 연 이야기는 마감 전까지 어제 건수(06시까지 2건이라 줄어 보이지 않게)


def test_15m_a4_the_close_counts_a_joined_line_by_the_word_it_was_written_with(db):
    """독립 평가에서 나온 것: 06시에 묶음이 붙어 쓴 줄(n = 묶음의 대표 낱말 건수)을 마감이 이야기의 대표 낱말로 다시 세어 0건이 됐다.
    붙은 뒤 이야기 낱말이 늘어도 그날 줄이 이미 있으면 새 사실이 있는지 다시 묻지 않는다."""
    usual = titles("Anthropic", 16) + titles("Ipo", 16) + titles("Debut", 16)
    feed = Minutes({
        **{i: [(0, usual)] for i in range(6)},
        6: [(0, usual + titles("Anthropic Ipo", 15))],
        7: [(0, usual), (60, titles("Anthropic Shares Debut", 15))],
    })  # fmt: skip
    llm = fake_llm()
    story.sync_now(db, feed, llm, at(7, 6), since=D0)
    story.sync_now(db, feed, llm, at(8, 0, 30), since=D0)
    assert len(stories(db)) == 1 and len(llm.asked) == 1
    assert [(r["day"], r["n"]) for r in db.execute("SELECT day, n FROM story_line ORDER BY day")] == [
        (day(6), 15),
        (day(7), 15),
    ]

# Market Knowledge Graph

English | [한국어](README.ko.md)

A knowledge graph of US companies, macro indicators, Fed statements and world events for my own AI assistant. Two nodes are linked only when a source document says they are linked, and every link keeps the sentence that says so.

Live: **[stock.wookie.me](https://stock.wookie.me)** (interface in Korean)

![The map on 2026-12-07: recent news on the left, indicators and the Fed in the middle with companies below them, and the AI's daily answers on the right](docs/img/graph.png)

## Why I built it

I ask Claude about stocks I hold. It could read a filing when I pointed at one, but it had no memory of how things connect: which indicators a company says it depends on, what the Fed blamed for inflation in June, which war moved oil in March. Web search gives it headlines, and a model asked to connect headlines will produce connections whether or not anyone stated them.

So the graph follows one rule. **The model never decides that A affects B. It finds a sentence where a source says so, and code checks that the sentence exists.** If KLA's 10-K says rising interest rates affect its business, there is a line from the policy rate to KLA with that sentence on it. If nobody wrote it down, there is no line.

## How it works

![Sources, what the model reads, the quote check in code, Postgres, and the three ways it is read](docs/img/pipeline.svg)

Numbers (prices, yields, CPI) go from the source straight into the database. A model is involved only where text has to be read, and there it works under three limits:

| Limit | What it stops | Where |
|---|---|---|
| The model gets a fixed list of ids (indicators, the Fed decision, recent events) and may link only those | Invented nodes such as "tightening cycle" | prompts in `flow.py`, `news.py`, `extract.py` |
| Each link must come with one sentence copied from the source. Code looks for it in the source text. Whitespace and curly quotes are normalized; any other difference is a rejection | Invented or paraphrased evidence | `extract.verify_quote` |
| Unique keys on what makes a fact the same fact | Duplicates when a job runs twice | `sql/schema.sql` |

Rejections are counted and reported by each job, not stored. In the test for the 10-K reader, a fake model returns five indicator links: one names a target outside the list (`tariffs`), one carries a made-up quote, and three are real. Three rows are inserted and two are rejected.

## What it downloads

Everything is public data. No scraping of news sites, and no article text is stored.

| Source | What is fetched | When | Needs |
|---|---|---|---|
| [SEC EDGAR](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) | Ticker list, a company's filing index, Form 4 XML (insider trades), 8-K item codes, the latest 10-K | When you add a company | A User-Agent with contact details, which SEC requires. At most 8 requests a second |
| [FRED](https://fred.stlouisfed.org) | Daily or monthly CSV for 9 series: Brent crude, CPI, energy CPI, policy rate, 2-year and 10-year yields, dollar index, unemployment, and bitcoin (Coinbase data; FRED asks for the citation, which the site shows) | Daily | No key |
| [ALFRED](https://alfred.stlouisfed.org) | The dates on which CPI and jobs figures were released | Daily | No key |
| [Federal Reserve](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm) | FOMC calendar, the text of each statement, and the minutes (released about three weeks after the meeting) | Daily | Nothing |
| [Wikipedia Current events](https://en.wikipedia.org/wiki/Portal:Current_events) | One page of wikitext per day | Daily, one request every 6 seconds | A descriptive User-Agent |
| [GDELT](https://www.gdeltproject.org/) | The article list files (outlet, headline, URL; no article text), one per minute | Daily, for the day before | A descriptive User-Agent |
| Anthropic API | Claude Haiku reads statements, minutes, 10-K excerpts and event lists, and translates a headline. Claude Sonnet answers yes/no questions about headlines and 10-K quotes, picks the indicator a headline reports on, and writes the daily answers | Only for text that has not been read yet | An API key |

Two sources were dropped because they refuse automated requests (BLS returns 403, GDELT's search API returns 429 on the first call). I did not work around either. GDELT's published list files are a different door and are read as offered.

Minutes are read the same way as statements, with the dollar index and Treasury yields added to the ids the model may link. A link from the minutes is dated on the day the minutes came out, not the meeting day, because that is when the world could read it. Each set of minutes is read once, even if nothing is found.

From Wikipedia, the model may pick at most 3 lines a week, only from four categories (war and sanctions, economic decisions by governments and central banks, energy supply, trade and tariffs), and only lines that link to a news article. The stored row is a one-line title, the line as it read that day, the article URL and the Wikipedia page it came from.

### Stories from headlines

Wikipedia misses most company news, so a second path counts words. Each day the English headlines of 38 business and news outlets are split into words and word pairs, and a word that appears at least 10 times and 2.5 times its busiest day of the previous nine becomes a candidate. Words that share headlines are grouped, and a group whose headlines come mostly from general news outlets is dropped. No list of topics or companies is involved.

The model is asked yes/no questions (do these headlines describe one event, is this the same story as one already alive, does today's spike continue it) and writes one Korean line per day. A story also goes on without a new spike: on a day when at least 10 headlines carry two or more of its words, the model is asked whether they report a new fact in the same story. It does not choose what matters: a story exists because of a count, and its size is today's count divided by the count before it appeared. A story stays for 30 days after its last line.

Each day's line keeps the main headline and up to two more that the model picks by number because they state a different fact, first one that names who said or did what set off the story (on 3 December the bitcoin crash and the NSA's quantum-encryption warning were the same story). Only headline, outlet and URL are kept.

A story is linked to an indicator or the Fed only when the model, shown that day's headlines and a list of ids, says one of the headlines itself reports on it ("Bitcoin falls below $80,000" reports the price of bitcoin). The line carries that headline. A story that merely mentions crypto gets no line. If a headline names a listed company, a line goes to that company by name match, without the model; the company is drawn as a small dot when its filings have not been loaded. Stored rows are counts, headlines and links.

## Table design

```mermaid
erDiagram
    company ||--o{ company_former_name : "was called"
    company ||--o{ filing_company : "files"
    filing  ||--o{ filing_company : "filed by"
    filing  ||--o{ insider_trade : "Form 4 lines"
    company ||--o{ relation : "has customer"
    filing  ||--o{ relation : "quoted from"
    company ||--o{ exposure : "says it depends on"
    series  ||--o{ exposure : "the indicator"
    filing  ||--o{ exposure : "quoted from"
    series  ||--o{ observation : "values"
    series  ||--o{ event : "sits on"
    event   ||--o{ claim : "from or to"
    series  ||--o{ claim : "from or to"
    company ||--o{ trade_plan : "private"
    trade_plan ||--o{ trade_plan_event : "log"

    company {
        bigint cik PK
        text ticker UK
        text name
    }
    filing {
        text accession PK
        text form
        date filed
        text items
    }
    insider_trade {
        text accession PK
        bigint seq PK
        text owner_name
        text code
        numeric shares
        date traded
    }
    relation {
        bigint cik FK
        text object_name
        bigint object_cik FK
        int fiscal_year
        text share
        text quote
        text accession FK
        text extracted_by
    }
    exposure {
        bigint cik PK
        text series_id PK
        text accession PK
        smallint strength
        text quote
    }
    series {
        text id PK
        text name
        text unit
        text source
    }
    observation {
        text series_id PK
        date period PK
        numeric value
        date known
    }
    event {
        bigint id PK
        text key UK
        text kind
        date happened
        date known
        text title
        text url
        text quote
        date read_at
    }
    claim {
        bigint id PK
        bigint from_event FK
        text from_series FK
        bigint to_event FK
        text to_series FK
        smallint strength
        date stated
        text quote
        boolean verified
        text url
    }
    trade_plan {
        bigint id PK
        bigint cik FK
        numeric entry
        numeric stop
        numeric target
        text status
    }
    trade_plan_event {
        bigint id PK
        bigint plan_id FK
        date happened
        text kind
        jsonb changes
        numeric qty
        text ref
    }
```

The full definition is one file, [`sql/schema.sql`](sql/schema.sql). It is applied on every start and is safe to run again. The choices behind it:

**Companies are keyed by CIK, not ticker.** Tickers change and get reused; SEC's number does not. `ticker` is nullable because some companies exist only as the other end of a relation. TSMC appears as KLA's customer without my having asked for TSMC's filings.

**`observation` has two dates.** `period` is the day or month the value describes, `known` is the day the world learned it. March CPI has `period = 2026-03-01` and `known = 2026-04-10`. Any query for "the world as of April 5" filters on `known` and correctly sees February's figure. FRED's release calendar only goes back one year, so the release dates come from ALFRED's full list.

**`claim` is the edge table, and its ends are constrained.** A claim runs from an event or a series to an event or a series. A check constraint requires exactly one "from" column and exactly one "to" column to be set, so an edge to a free-text concept cannot be stored at all. `stated` is the day the source said it. `verified` records whether the quote was matched against the source, and a second check refuses `verified = true` without a quote. Claims entered by hand from news articles are stored with `verified = false`, normally without a quote, and shown as unverified.

**`exposure` and `relation` hang off the filing that states them.** Both carry `quote` and `accession`, so each one can be traced to a document on sec.gov. The key includes the accession number, which means a new 10-K adds rows next to last year's, and the graph shows the latest filing as of the date you are looking at.

**Running a job twice inserts nothing.** `relation` and `claim` use `UNIQUE NULLS NOT DISTINCT`, because a customer the 10-K does not name ("one customer accounted for 12%") has a null name and must still count as the same fact the second time. `event.read_at` and the `news_day` table record what has already been sent to the model, so a rerun costs no API calls.

**The trade ledger has no money columns.** `trade_plan` holds my entry, stop and target prices and a reason. `trade_plan_event` is append-only: every change and every fill is a new row, nothing is edited. Quantity lives only in that log, and the public API converts it to a percentage weight. A test fails if `/api/graph` ever returns a key named `qty`, `shares`, `account` or `price`.

## Reading the graph at a past date

`graph.read(conn, asof)` returns nodes, links and scores using only rows known on that date. The site's date slider calls it week by week.

- A link from a Fed statement is alive only while the most recent statement still says it. If June's statement ties inflation to energy prices and September's does not, the line is gone from September on.
- 10-K links come from the latest 10-K filed by that date, and only from quotes that a second call judged to say the company is affected by that indicator. The reader looks for broad factors ("energy or oil prices"), so a sentence about electricity costs could land on Brent crude; that check hides it.
- Event links fade over a year, but a news event leaves the map after 120 days even with links. An event with no link disappears after 30 days, an 8-K after 90.
- The news column puts this week's FOMC decision on top (from the Fed calendar, within 7 days). Stories follow: first those tied to a daily indicator that moved more than 1.5 times its usual 7-day move (the bitcoin story on the day bitcoin fell 27% in a week), shown next to that move without saying one caused the other, then the rest by their biggest day in the last week. Only stories with a new headline in the last 7 days, or whose word ran at least 3 times its usual count on some day that week, are listed; the quiet ones are folded behind one line that shows, when opened, how many days ago each last had news. A story's title is its latest headline, and it shows how many days it has been running. Wikipedia events stay visible only if they gained a link in the last 30 days; the rest are folded.
- Node size is a score: (link weight + how far the indicator moved against its usual 91-day move + days since the last new fact) / 3. It is arithmetic over stored rows. The model only picks a strength of 1, 2 or 3 for each link, with the quote as its evidence.

## Daily questions

Every morning `onto ask` stores three questions and answers in the `ask` table, and the site shows them. A visitor's click never calls a model.

- Code picks the subjects by the numbers and fills in fixed sentences; the model does not write questions. (1) The daily indicator that moved most in the last 7 days: "비트코인이 일주일 새 27.4% 떨어졌던데 왜 그렇대요?" ("Bitcoin fell 27.4% in a week. Why, according to the sources?"). (2) The Fed: with a decision in the next 7 days, what the last statement said ahead of it; otherwise what the last statement was worried about. (3) The indicator with 10-K links that moved most: which companies said they are affected by it. A question with nothing to fill is skipped.
- Claude Sonnet answers by calling three read-only tools over the public graph and the filing list, for up to six turns. Each call, its input and what it returned are stored and shown under the answer.
- Code then checks that every source URL and every link in the answer came back from a tool. An answer is dropped if it fails that check, has no source, or tells the reader to buy or sell or predicts a price. The word filter does not catch every phrasing.

## MCP tools

| Tool | Does |
|---|---|
| `find_company` | Looks a company up by ticker, name or former name |
| `recent_filings` | Filings since a date, with links to sec.gov |
| `insider_trades` | Form 4 transactions, one row per line of the form |
| `company_relations` | Major customers named in the 10-K, with quotes |
| `watchlist`, `whats_new` | The companies refreshed every morning, and what they filed since a date |
| `flow_asof` | Indicator values, events and claims as known on a given date |
| `add_event`, `add_claim` | Adds a hand-entered event or a link a source states |
| `set_plan`, `record_trade`, `my_plans` | The private trade-plan ledger |
| `check_holdings` | For each planned or held stock: filings, stories and Fed decisions since the plan date, how the indicators its 10-K names have moved, and the price against the stop and target. It returns no quantities. The model on the phone matches these facts against my written reason; it does not say buy or sell |

The server uses GitHub OAuth and then checks the login against one allowed account. OAuth alone would let any GitHub user in.

## Run it yourself

It runs on anything with Python and Postgres: a laptop, a mini PC at home, a small rented server. You need Python 3.12+, [uv](https://docs.astral.sh/uv/), Postgres 15+ and an Anthropic API key.

```sh
git clone https://github.com/sleepy-wook/market-knowledge-graph.git
cd market-knowledge-graph
uv sync

# Postgres with the two databases the example config expects
docker run -d --name onto-pg -p 5432:5432 \
  -e POSTGRES_USER=onto -e POSTGRES_PASSWORD=onto -e POSTGRES_DB=onto postgres:17
docker exec onto-pg createdb -U onto onto_test

cp .env.example .env
```

Fill in `.env`:

- `SEC_USER_AGENT`: your app name and an email address, for example `my-graph you@example.com`
- `ANTHROPIC_API_KEY`
- `ONTO_DSN` and `ONTO_TEST_DSN`: the defaults match the Docker command above

Load data. Tables are created on first run.

```sh
uv run onto flow-sync --since 2026-01-01   # indicators, release dates, Fed statements
uv run onto add KLAC                       # a company: filings, insider trades, 10-K customers and exposures
uv run onto news-sync                      # world events from 2026-01-01; slow on the first run
uv run onto-mcp --web-only                 # the site at http://127.0.0.1:8101
```

`flow-sync --no-llm` loads the indicators without an API key. Add companies after the first `flow-sync`, since a 10-K exposure is stored only if its indicator exists.

To follow companies day by day, put them on the watch list. `onto refresh` then fetches new filings and insider trades for each of them, and reads a 10-K only when a new one appears. At most 20 companies are watched at once.

```sh
uv run onto watch add KLAC --note "equipment"   # also: watch remove KLAC, watch list
uv run onto refresh
```

To keep it current, run `flow-sync` and `story-sync` every 15 minutes and the other jobs once a day. FRED posts a release 20 to 40 minutes after it comes out, and daily series at different hours. `story-sync` counts today's headlines so far (UTC) and opens or continues a story as soon as a word spikes; the first run 20 minutes after UTC midnight reads the whole previous day again and replaces its counts and lines with the final ones. `flock` skips a run while the last one is still going:

```cron
*/15 * * * * cd ~/market-knowledge-graph && flock -n /tmp/onto-flow-sync.lock ~/.local/bin/uv run onto flow-sync >> flow-sync.log 2>&1
45 6 * * * cd ~/market-knowledge-graph && ~/.local/bin/uv run onto minutes-sync >> minutes-sync.log 2>&1
50 6 * * * cd ~/market-knowledge-graph && ~/.local/bin/uv run onto news-sync >> news-sync.log 2>&1
*/15 * * * * cd ~/market-knowledge-graph && flock -n /tmp/onto-story-sync.lock ~/.local/bin/uv run onto story-sync >> story-sync.log 2>&1
10 7 * * 2-6 cd ~/market-knowledge-graph && ~/.local/bin/uv run onto sync-kis >> sync-kis.log 2>&1
20 7 * * * cd ~/market-knowledge-graph && ~/.local/bin/uv run onto refresh >> refresh.log 2>&1
30 7 * * * cd ~/market-knowledge-graph && ~/.local/bin/uv run onto ask >> ask.log 2>&1
40 7 * * * cd ~/market-knowledge-graph && ~/.local/bin/uv run onto check >> check.log 2>&1
```

Each job writes its result (ok, or the error) to the `job_run` table. `onto check` runs last and lists what went wrong that morning: a job that did not run or failed, a CPI release with no event, an FOMC event that is not a rate decision, an indicator with no new value for too long. On days with problems the list appears at the bottom of `/plans`; error text stays in the database. If the check itself has not run by 07:50, `/plans` says so, so a stopped check does not look like a clean morning.

### Connecting Claude

The server listens on `127.0.0.1:8101` only. To use it from the Claude app, put an HTTPS tunnel or reverse proxy in front of it, then:

1. Create a GitHub OAuth app whose callback URL is `<your public URL>/auth/callback`.
2. Set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `ONTO_MCP_BASE_URL` (the public URL) and `ONTO_ALLOWED_GITHUB_LOGIN` (your GitHub username) in `.env`.
3. Run `uv run onto-mcp`. It refuses to start if any of the four is missing.
4. Add `<your public URL>/mcp` as a custom connector in Claude.

[`deploy/`](deploy) has the systemd unit and the nightly `pg_dump` script I use.

`onto sync-kis` records fills from a Korea Investment & Securities account into the ledger. It is optional and only useful with that broker.

## Tests

```sh
uv run pytest -q
```

The tests need Postgres and nothing else. Network responses are recorded files under `tests/fixtures` (real 2026 responses from SEC, FRED, the Fed and Wikipedia), and the model is a function that returns a fixed JSON file. A request for a URL that was not recorded fails the test, which catches fetches the code should not be making. Tests drop and recreate everything in `ONTO_TEST_DSN` on each run, and refuse to start unless that database name ends in `_test`.

## Limits

- Coverage is whatever you add. The live site has five companies.
- "A source said A led to B" is not "A caused B". The graph records statements. The Fed can be wrong, and a 10-K risk section lists things that may never happen.
- Event selection leans toward whatever dominates the Wikipedia page that week. In 2026 that has been the Iran war and oil.
- Company tags on stories come from matching words against SEC company names, and some are wrong (a Verizon story tagged with AT&T).
- Which indicator a headline reports on, and whether a 10-K sentence is about an indicator, are model judgments. A wrong yes draws a wrong line. An answer that cannot be read draws none.
- Customer extraction reads only the passages of a 10-K around phrases like "accounted for" and "10% of total revenues". A customer named elsewhere is missed.
- Site text, code comments and commit messages are in Korean. Prompts are in English.

This is a personal research tool. It places no orders and gives no investment advice.

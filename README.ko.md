# Market Knowledge Graph

[English](README.md) | 한국어

미국 기업, 거시 지표, 연준 성명, 세계 사건을 잇는 지식 그래프다. 내 AI 비서가 쓰려고 만들었다. 두 노드는 출처 문서가 둘이 이어져 있다고 말할 때만 연결하고, 모든 연결에는 그렇게 말한 문장이 붙어 있다.

사이트: **[stock.wookie.me](https://stock.wookie.me)** (화면은 한국어)

![2026-12-07의 지도: 왼쪽은 최근 뉴스, 가운데는 지표와 연준 그리고 그 아래 회사, 오른쪽은 AI가 매일 아침 만든 답](docs/img/graph.png)

## 만든 이유

내가 가진 종목을 두고 Claude에게 묻는다. 공시 하나를 짚어 주면 Claude는 그걸 읽을 수 있었지만, 무엇이 무엇과 이어지는지는 기억하지 못했다. 어떤 기업이 스스로 어떤 지표에 기댄다고 말하는지, 6월에 연준이 인플레이션의 원인으로 무엇을 꼽았는지, 3월에 어떤 전쟁이 유가를 움직였는지 같은 것이다. 웹 검색은 헤드라인을 준다. 그리고 헤드라인을 이으라고 하면 모델은 누가 그렇게 말했든 안 했든 연결을 만들어 낸다.

그래서 그래프는 규칙 하나를 따른다. **모델은 A가 B에 영향을 준다고 절대 판단하지 않는다. 모델은 출처가 그렇게 말한 문장을 찾고, 코드는 그 문장이 실제로 있는지 확인한다.** KLA의 10-K에 금리 상승이 사업에 영향을 준다고 쓰여 있으면, 기준금리에서 KLA로 가는 선이 그 문장을 달고 생긴다. 아무도 적어 두지 않았으면 선은 없다.

## 동작 방식

![출처, 모델이 읽는 것, 코드의 인용 검사, Postgres, 그리고 그래프를 읽는 세 가지 방법](docs/img/pipeline.svg)

숫자(가격, 금리, CPI)는 출처에서 곧바로 데이터베이스로 들어간다. 모델은 글을 읽어야 하는 곳에만 쓰고, 거기서도 세 가지 제한 아래에서 일한다.

| 제한 | 막는 것 | 위치 |
|---|---|---|
| 모델은 고정된 id 목록(지표, 연준 결정, 최근 사건)을 받고 그 안에서만 연결할 수 있다 | "긴축 사이클" 같은 지어낸 노드 | `flow.py`, `news.py`, `extract.py`의 프롬프트 |
| 연결마다 출처에서 그대로 베낀 문장 하나가 있어야 한다. 코드가 그 문장을 출처 원문에서 찾는다. 공백과 곱슬 따옴표는 정규화하고, 그 밖의 차이가 하나라도 있으면 거부한다 | 지어내거나 바꿔 말한 근거 | `extract.verify_quote` |
| 같은 사실인지를 가르는 값에 유니크 키 | 작업이 두 번 돌 때 생기는 중복 | `sql/schema.sql` |

거부된 것은 저장하지 않고, 작업마다 개수를 세어 보고한다. 10-K를 읽는 부분의 테스트에서 가짜 모델이 지표 연결 다섯 개를 돌려준다. 하나는 목록 밖의 대상(`tariffs`)을 가리키고, 하나는 지어낸 인용을 달고 있고, 셋은 진짜다. 세 행이 들어가고 두 개는 거부된다.

## 내려받는 것

전부 공개 데이터다. 뉴스 사이트를 스크래핑하지 않고, 기사 본문도 저장하지 않는다.

| 출처 | 가져오는 것 | 시점 | 필요한 것 |
|---|---|---|---|
| [SEC EDGAR](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) | 티커 목록, 기업의 공시 색인, Form 4 XML(내부자 거래), 8-K 항목 코드, 최신 10-K | 기업을 추가할 때 | SEC가 요구하는 연락처를 담은 User-Agent. 초당 최대 8회 요청 |
| [FRED](https://fred.stlouisfed.org) | 9개 시리즈의 일별 또는 월별 CSV: 브렌트유, CPI, 에너지 CPI, 기준금리, 2년물과 10년물 금리, 달러 인덱스, 실업률, 비트코인(Coinbase 자료라 FRED가 출처 표기를 요구하고, 사이트에 표기한다) | 매일 | 키 없음 |
| [ALFRED](https://alfred.stlouisfed.org) | CPI와 고용 지표가 발표된 날짜 | 매일 | 키 없음 |
| [Federal Reserve](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm) | FOMC 일정, 각 성명 원문, 의사록(회의 약 3주 뒤 공개) | 매일 | 없음 |
| [Wikipedia Current events](https://en.wikipedia.org/wiki/Portal:Current_events) | 하루에 위키텍스트 한 페이지 | 매일, 6초에 한 번 요청 | 용도를 밝힌 User-Agent |
| [GDELT](https://www.gdeltproject.org/) | 기사 목록 파일(매체, 헤드라인, URL만 있고 기사 본문은 없음), 1분에 하나씩 | 매일, 전날 것 | 용도를 밝힌 User-Agent |
| Anthropic API | Claude Haiku가 성명, 의사록, 10-K 발췌, 사건 목록을 읽고 헤드라인을 번역한다. Claude Sonnet은 헤드라인과 10-K 인용에 관한 예/아니오 질문에 답하고, 헤드라인이 말하는 지표를 고르고, 매일의 답변을 쓴다 | 아직 읽지 않은 글에만 | API 키 |

두 출처는 자동 요청을 거부해서 뺐다(BLS는 403을, GDELT 검색 API는 첫 호출부터 429를 돌려준다). 어느 쪽도 우회하지 않았다. GDELT가 공개한 목록 파일은 다른 입구이고, 제공되는 방식 그대로 읽는다.

의사록은 성명과 같은 방식으로 읽되, 모델이 연결할 수 있는 id에 달러 인덱스와 국채 금리가 더해진다. 의사록에서 나온 연결의 날짜는 회의 날이 아니라 의사록이 나온 날이다. 세상이 그 내용을 읽을 수 있게 된 날이 그날이기 때문이다. 의사록은 아무것도 찾지 못해도 한 번만 읽는다.

Wikipedia에서 모델은 일주일에 최대 3줄만 고를 수 있다. 네 범주(전쟁과 제재, 정부와 중앙은행의 경제 결정, 에너지 공급, 무역과 관세)에서만, 그리고 뉴스 기사로 링크된 줄만 고를 수 있다. 저장하는 행은 한 줄짜리 제목, 그날 적혀 있던 그대로의 줄, 기사 URL, 그 줄이 나온 Wikipedia 페이지다.

### 헤드라인에서 나온 이야기

Wikipedia는 기업 뉴스를 대부분 놓친다. 그래서 두 번째 경로는 단어를 센다. 매일 경제 매체와 뉴스 매체 38곳의 영어 헤드라인을 단어와 단어 쌍으로 쪼갠다. 10번 이상 나오고, 앞선 9일 중 가장 많았던 날의 2.5배에 이른 단어가 후보가 된다. 같은 헤드라인에 함께 나오는 단어끼리 묶고, 헤드라인 대부분이 일반 뉴스 매체에서 온 묶음은 버린다. 주제 목록이나 기업 목록은 쓰지 않는다.

모델에게는 예/아니오 질문(이 헤드라인들이 한 사건을 말하는지, 이미 살아 있는 이야기와 같은 이야기인지, 오늘의 급증이 그 이야기를 잇는지)을 묻고, 하루 한 줄을 한국어로 쓰게 한다. 다시 튀지 않아도 이야기 단어가 둘 이상 든 헤드라인이 그날 10건 이상이면, 같은 이야기에 새 사실이 있는지 묻고 예면 줄을 붙인다. 무엇이 중요한지는 모델이 고르지 않는다. 이야기는 개수 때문에 생기고, 크기는 오늘 개수를 이야기가 나타나기 전 개수로 나눈 값이다. 이야기는 마지막 줄 이후 30일 동안 남는다.

줄마다 대표 헤드라인과 함께, 다른 사실을 말하는 헤드라인을 모델이 번호로 최대 두 개 더 고른다. 이야기를 일으킨 쪽(누가 말하거나 한 일)을 담은 헤드라인이 먼저다(12월 3일에는 비트코인 폭락과 NSA의 양자 암호 경고가 한 이야기였다). 헤드라인, 매체, URL만 남긴다.

이야기에서 지표나 연준으로 가는 선은, 그날 헤드라인과 id 목록을 받은 모델이 어느 헤드라인이 그것을 직접 말한다고 고를 때만 생긴다("Bitcoin falls below $80,000"은 비트코인 가격을 말한다). 선에는 그 헤드라인이 붙는다. 암호화폐를 언급만 한 이야기에는 선이 없다. 헤드라인에 목록에 있는 기업 이름이 나오면 모델 없이 이름이 같아서 그 기업으로 선이 가고, 공시를 아직 불러오지 않은 기업은 작은 점으로 그린다. 저장하는 행은 개수, 헤드라인, 링크다.

## 테이블 설계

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

전체 정의는 파일 하나, [`sql/schema.sql`](sql/schema.sql)에 있다. 시작할 때마다 적용되고, 다시 실행해도 안전하다. 그 뒤에 있는 선택은 다음과 같다.

**기업의 키는 티커가 아니라 CIK다.** 티커는 바뀌고 재사용되지만 SEC의 번호는 그렇지 않다. 어떤 기업은 관계의 반대쪽 끝으로만 존재하기 때문에 `ticker`는 null을 허용한다. TSMC는 내가 TSMC의 공시를 요청한 적이 없어도 KLA의 고객으로 나타난다.

**`observation`에는 날짜가 두 개 있다.** `period`는 값이 가리키는 날이나 달이고, `known`은 세상이 그 값을 알게 된 날이다. 3월 CPI는 `period = 2026-03-01`, `known = 2026-04-10`이다. "4월 5일 기준의 세상"을 묻는 쿼리는 모두 `known`으로 거르므로 2월 수치를 제대로 본다. FRED의 발표 일정은 1년 전까지만 있어서, 발표일은 ALFRED의 전체 목록에서 가져온다.

**`claim`은 엣지 테이블이고, 양 끝이 제약된다.** claim은 사건이나 시리즈에서 사건이나 시리즈로 이어진다. check 제약이 "from" 열과 "to" 열을 정확히 하나씩만 채우도록 요구하므로, 자유 텍스트 개념으로 가는 엣지는 아예 저장할 수 없다. `stated`는 출처가 그 말을 한 날이다. `verified`는 인용을 출처와 대조했는지를 기록하고, 두 번째 check는 인용 없는 `verified = true`를 거부한다. 뉴스 기사를 보고 손으로 넣은 claim은 `verified = false`로, 보통 인용 없이 저장되고 미검증으로 표시된다.

**`exposure`와 `relation`은 그것을 말한 공시에 매달린다.** 둘 다 `quote`와 `accession`을 가지므로, 각 행을 sec.gov의 문서까지 따라갈 수 있다. 키에 accession 번호가 들어간다. 그래서 새 10-K는 작년 행 옆에 행을 더하고, 그래프는 보고 있는 날짜 기준의 최신 공시를 보여 준다.

**작업을 두 번 돌려도 아무것도 들어가지 않는다.** `relation`과 `claim`은 `UNIQUE NULLS NOT DISTINCT`를 쓴다. 10-K가 이름을 밝히지 않은 고객("one customer accounted for 12%")은 이름이 null이지만, 두 번째에도 같은 사실로 쳐야 하기 때문이다. `event.read_at`과 `news_day` 테이블은 이미 모델에 보낸 것을 기록하므로, 다시 돌려도 API 호출이 생기지 않는다.

**거래 장부에는 금액 열이 없다.** `trade_plan`에는 내 진입가, 손절가, 목표가와 이유가 들어간다. `trade_plan_event`는 추가 전용이다. 모든 변경과 모든 체결이 새 행이 되고, 수정되는 행은 없다. 수량은 그 로그에만 있고, 공개 API는 이를 퍼센트 비중으로 바꾼다. `/api/graph`가 `qty`, `shares`, `account`, `price`라는 키를 하나라도 돌려주면 테스트가 실패한다.

## 과거 날짜로 그래프 읽기

`graph.read(conn, asof)`는 그 날짜에 알려져 있던 행만으로 노드, 링크, 점수를 돌려준다. 사이트의 날짜 슬라이더가 이 함수를 한 주씩 호출한다.

- 연준 성명에서 나온 링크는 가장 최근 성명이 여전히 그렇게 말하는 동안만 살아 있다. 6월 성명이 인플레이션을 에너지 가격과 엮었고 9월 성명은 그러지 않았다면, 그 선은 9월부터 사라진다.
- 10-K 링크는 그 날짜까지 제출된 최신 10-K에서 오고, 그 문장이 회사가 그 지표에 영향받는다고 말한다고 한 번 더 판정한 인용만 그린다. 뽑을 때는 넓은 요인("energy or oil prices")으로 찾기 때문에 전기 요금 문장이 브렌트유에 붙을 수 있는데, 이 판정이 그것을 숨긴다.
- 사건 링크는 1년에 걸쳐 흐려지지만, 뉴스 사건은 링크가 있어도 120일 뒤에는 지도에서 빠진다. 링크가 없는 사건은 30일, 8-K는 90일 뒤에 사라진다.
- 뉴스 칸 맨 위에는 이번 주 FOMC 결정이 온다(연준 일정에서 7일 안의 것). 그 아래 이야기는 이어진 일간 지표가 평소 7일 움직임의 1.5배 넘게 움직인 것이 먼저다(비트코인이 일주일 새 27% 빠진 날의 비트코인 이야기). 그 움직임을 옆에 적지만 하나가 다른 하나의 원인이라고 하지는 않는다. 나머지는 지난 일주일 중 가장 크게 튄 날 순이다. 지난 7일 안에 새 제목이 붙었거나 그 주에 낱말이 하루라도 평소의 3배 넘게 나온 이야기만 펼치고, 조용해진 이야기는 한 줄로 접는다(펼치면 마지막 소식이 며칠 전인지). 이야기 제목은 가장 최근 소식이고, 며칠째인지 적는다. 위키백과 사건은 지난 30일 안에 링크가 생긴 것만 보이고 나머지는 접어 둔다.
- 노드 크기는 점수이며, (링크 가중치 + 지표가 평소 91일 변동폭에 비해 얼마나 움직였는지 + 마지막 새 사실 이후 지난 일수) / 3으로 계산한다. 저장된 행에 대한 산술일 뿐이다. 모델이 하는 일은 링크마다 강도를 1, 2, 3 중에서 고르는 것뿐이고, 근거는 인용이다.

## 매일의 질문

매일 아침 `onto ask`가 질문과 답 세 쌍을 `ask` 테이블에 저장하고, 사이트가 이를 보여 준다. 방문자가 클릭해도 모델은 호출되지 않는다.

- 주제는 코드가 숫자로 고르고, 정해 둔 문장에 채운다. 모델은 질문을 쓰지 않는다. (1) 지난 7일 가장 크게 움직인 일간 지표: "비트코인이 일주일 새 27.4% 떨어졌던데 왜 그렇대요?" (2) 연준: 7일 안에 결정이 있으면 그 앞두고 지난 성명이 한 말, 없으면 지난 성명이 걱정한 것. (3) 10-K 링크가 있는 지표 중 가장 많이 움직인 것: 그 지표에 영향받는다고 밝힌 회사. 채울 것이 없는 질문은 건너뛴다.
- Claude Sonnet은 공개 그래프와 공시 목록을 보는 읽기 전용 도구 세 개를 불러 가며 최대 여섯 턴 동안 답한다. 호출마다 그 입력과 돌려받은 결과를 저장하고 답 아래에 보여 준다.
- 그다음 코드가 출처 URL과 답 안의 링크가 모두 도구에서 돌아온 것인지 확인한다. 이 검사를 통과하지 못하거나, 출처가 없거나, 독자에게 사라거나 팔라고 하거나, 가격을 예측하는 답은 버린다. 단어 필터가 모든 표현을 잡아내지는 못한다.

## MCP 도구

| 도구 | 하는 일 |
|---|---|
| `find_company` | 티커, 이름, 이전 이름으로 기업을 찾는다 |
| `recent_filings` | 어떤 날짜 이후의 공시와 sec.gov 링크 |
| `insider_trades` | Form 4 거래, 양식의 한 줄당 한 행 |
| `company_relations` | 10-K에 이름이 나온 주요 고객과 인용 |
| `watchlist`, `whats_new` | 매일 아침 갱신하는 기업들과, 그 기업들이 어떤 날짜 이후 제출한 공시 |
| `flow_asof` | 주어진 날짜에 알려져 있던 지표 값, 사건, claim |
| `add_event`, `add_claim` | 손으로 넣는 사건이나 출처가 밝힌 링크를 추가한다 |
| `set_plan`, `record_trade`, `my_plans` | 비공개 거래 계획 장부 |
| `check_holdings` | 계획 중이거나 보유한 종목마다: 계획일 이후의 공시, 이야기, 연준 결정, 그 10-K가 꼽은 지표의 움직임, 손절가와 목표가 대비 가격. 수량은 돌려주지 않는다. 휴대폰의 모델이 이 사실들을 내가 적어 둔 이유와 맞춰 볼 뿐, 사라 팔라고 하지는 않는다 |

서버는 GitHub OAuth를 쓰고, 그다음 로그인한 계정이 허용된 계정 하나와 같은지 확인한다. OAuth만으로는 어떤 GitHub 사용자든 들어올 수 있다.

## 직접 돌려 보기

Python과 Postgres가 있으면 어디서든 돌아간다. 노트북, 집의 미니 PC, 작은 임대 서버 모두 된다. Python 3.12+, [uv](https://docs.astral.sh/uv/), Postgres 15+, Anthropic API 키가 필요하다.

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

`.env`를 채운다.

- `SEC_USER_AGENT`: 앱 이름과 이메일 주소. 예를 들면 `my-graph you@example.com`
- `ANTHROPIC_API_KEY`
- `ONTO_DSN`과 `ONTO_TEST_DSN`: 기본값이 위 Docker 명령과 맞는다

데이터를 불러온다. 테이블은 처음 실행할 때 만들어진다.

```sh
uv run onto flow-sync --since 2026-01-01   # indicators, release dates, Fed statements
uv run onto add KLAC                       # a company: filings, insider trades, 10-K customers and exposures
uv run onto news-sync                      # world events from 2026-01-01; slow on the first run
uv run onto-mcp --web-only                 # the site at http://127.0.0.1:8101
```

`flow-sync --no-llm`은 API 키 없이 지표를 불러온다. 10-K exposure는 그 지표가 있을 때만 저장되므로, 기업은 첫 `flow-sync` 뒤에 추가한다.

기업을 날마다 따라가려면 관심 목록에 넣는다. 그러면 `onto refresh`가 기업마다 새 공시와 내부자 거래를 가져오고, 10-K는 새로 나왔을 때만 읽는다. 한 번에 최대 20개 기업까지 지켜본다.

```sh
uv run onto watch add KLAC --note "equipment"   # also: watch remove KLAC, watch list
uv run onto refresh
```

최신 상태를 유지하려면 `flow-sync`와 `story-sync`는 15분마다, 나머지 작업은 하루에 한 번 돌린다. FRED는 발표 20~40분 뒤에 값을 올리고, 일간 지표는 지표마다 올리는 시각이 다르다. `story-sync`는 오늘(UTC) 지금까지의 기사 제목을 세어 낱말이 튀면 그때 이야기를 열거나 잇고, UTC 자정 20분 뒤 첫 실행이 어제 하루 전체를 다시 읽어 건수와 줄을 확정한다. `flock`은 앞 실행이 아직 돌고 있으면 그 차례를 건너뛴다.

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

작업마다 결과(ok 또는 오류)를 `job_run` 테이블에 쓴다. `onto check`는 마지막에 돌고, 그날 아침 잘못된 것을 나열한다. 돌지 않았거나 실패한 작업, 사건이 없는 CPI 발표, 금리 결정이 아닌 FOMC 사건, 너무 오래 새 값이 없는 지표 같은 것이다. 문제가 있는 날에는 그 목록이 `/plans` 맨 아래에 나타나고, 오류 문구는 데이터베이스에 남는다. 07:50까지 점검 자체가 돌지 않았으면 `/plans`가 그렇게 알려 준다. 멈춘 점검이 문제없는 아침처럼 보이지 않게 하려는 것이다.

### Claude 연결하기

서버는 `127.0.0.1:8101`에서만 듣는다. Claude 앱에서 쓰려면 앞에 HTTPS 터널이나 리버스 프록시를 두고 다음을 한다.

1. 콜백 URL이 `<your public URL>/auth/callback`인 GitHub OAuth 앱을 만든다.
2. `.env`에 `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `ONTO_MCP_BASE_URL`(공개 URL), `ONTO_ALLOWED_GITHUB_LOGIN`(본인 GitHub 사용자 이름)을 설정한다.
3. `uv run onto-mcp`를 실행한다. 넷 중 하나라도 빠지면 시작하지 않는다.
4. Claude에서 `<your public URL>/mcp`를 사용자 지정 커넥터로 추가한다.

[`deploy/`](deploy)에는 내가 쓰는 systemd 유닛과 매일 밤 도는 `pg_dump` 스크립트가 있다.

`onto sync-kis`는 한국투자증권 계좌의 체결을 장부에 기록한다. 선택 사항이고, 그 증권사를 쓸 때만 쓸모가 있다.

## 테스트

```sh
uv run pytest -q
```

테스트에는 Postgres만 있으면 된다. 네트워크 응답은 `tests/fixtures` 아래에 녹화해 둔 파일(SEC, FRED, 연준, Wikipedia의 실제 2026년 응답)이고, 모델은 고정된 JSON 파일을 돌려주는 함수다. 녹화되지 않은 URL을 요청하면 테스트가 실패하므로, 코드가 하지 말아야 할 요청을 잡아낸다. 테스트는 실행할 때마다 `ONTO_TEST_DSN`의 모든 것을 지우고 다시 만들며, 그 데이터베이스 이름이 `_test`로 끝나지 않으면 시작하지 않는다.

## 한계

- 다루는 범위는 직접 추가한 만큼이다. 운영 중인 사이트에는 기업이 다섯 곳 있다.
- "출처가 A가 B로 이어졌다고 말했다"는 "A가 B를 일으켰다"가 아니다. 그래프는 발언을 기록한다. 연준도 틀릴 수 있고, 10-K의 위험 요인 항목에는 끝내 일어나지 않을 수도 있는 일이 나열된다.
- 사건 선택은 그 주 Wikipedia 페이지를 차지한 주제 쪽으로 기운다. 2026년에는 이란 전쟁과 유가였다.
- 이야기에 붙는 기업 태그는 단어를 SEC 기업 이름과 맞춰서 정하므로, 일부는 틀린다(Verizon 이야기에 AT&T가 붙는 식).
- 헤드라인이 어느 지표를 말하는지, 10-K 문장이 그 지표 이야기인지는 모델의 판정이다. 틀린 예는 틀린 선이 되고, 읽을 수 없는 답은 선을 만들지 않는다.
- 고객 추출은 10-K에서 "accounted for", "10% of total revenues" 같은 문구 주변 구절만 읽는다. 다른 곳에 이름이 나온 고객은 놓친다.
- 사이트 문구, 코드 주석, 커밋 메시지는 한국어다. 프롬프트는 영어다.

이것은 개인 연구 도구다. 주문을 넣지 않고 투자 조언도 하지 않는다.

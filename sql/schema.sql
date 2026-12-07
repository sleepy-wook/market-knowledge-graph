-- 과제 1 · 2: 사용자가 쓴다. db.apply_schema가 매번 이 파일을 실행하므로 여러 번 실행해도 안전하게(IF NOT EXISTS).
--
-- 담아야 할 것(테스트가 확인하는 것):
--   회사      : cik(기본키), ticker(없을 수 있음: TSMC 같은 '관계로만 생긴' 회사), name
--   옛 이름    : KLA TENCOR CORP → KLAC로 찾을 수 있게
--   공시      : accession(유일), 회사, form, filed, items, url
--   임원 매매  : Form 4 거래 한 줄씩. 같은 공시를 두 번 넣어도 늘지 않게 무엇을 유일 키로 할지 정하기
--   관계      : 주어 회사 → 관계 종류 → 대상(이름, 아는 경우 cik) + 회계연도 · 비중 · 인용문 · 출처 url
--              공개/비공개 표시(체험판에는 공개만), 언제 뽑았는지, 어떤 모델이 뽑았는지
--   (선택) 거절 기록: 인용 검증에 떨어진 사실도 남겨 두면 나중에 AI 품질을 볼 수 있다
--
-- 생각해 볼 것: 관계의 '같은 사실'은 무엇으로 판단하나(두 번째 실행에서 0줄이 되려면)?

CREATE TABLE IF NOT EXISTS company (
    cik    bigint PRIMARY KEY,   -- SEC 고유번호, 절대 안 바뀜
    ticker text UNIQUE,          -- TSMC처럼 관계로만 생긴 회사는 비어 있을 수 있음
    name   text NOT NULL
);

CREATE TABLE IF NOT EXISTS company_former_name (
    cik        bigint NOT NULL REFERENCES company(cik),
    name       text   NOT NULL,
    valid_from date   NOT NULL,
    valid_to   date,
    PRIMARY KEY (cik, name)
);

CREATE TABLE IF NOT EXISTS filing (
	accession	text PRIMARY KEY,
	form		text NOT NULL,
	filed		date NOT NULL,
	items		text[] NOT NULL DEFAULT '{}',
	document	text NOT NULL
);

CREATE TABLE IF NOT EXISTS filing_company (
	accession	text NOT NULL REFERENCES filing(accession),
	cik			bigint NOT NULL REFERENCES company(cik),
	PRIMARY KEY (cik, accession)
);

CREATE TABLE IF NOT EXISTS insider_trade (
	accession	text NOT NULL REFERENCES filing(accession),
	seq			bigint NOT NULL, -- 순서대로 1씩 올라가는 로직
	owner_name	text NOT NULL,
	owner_cik	bigint NOT NULL,
	title		text,
	code		text NOT NULL,
	shares		numeric NOT NULL,
	price		numeric,
	traded		date NOT NULL,
	plan_10b5_1	boolean,
	PRIMARY KEY (accession, seq)
);

CREATE TABLE IF NOT EXISTS relation (
	cik			bigint NOT NULL REFERENCES company(cik),
	relation	text NOT NULL CHECK (relation in ('has_customer', 'has_supplier', 'subsidiary_of')),
	object_name	text,
	object_cik	bigint REFERENCES company(cik),
	fiscal_year	int NOT NULL,
	share		text,
	quote		text NOT NULL,
	accession	text NOT NULL REFERENCES filing(accession),
	visibility	text NOT NULL CHECK (visibility in ('private', 'public')),
	extracted_at	timestamptz NOT NULL DEFAULT now(),
	extracted_by	text NOT NULL,
	UNIQUE NULLS NOT DISTINCT (cik, relation, object_name, fiscal_year, share, accession)
);

-- 마일스톤 2: 내 매매 계획 장부. 금액 칸은 없다. 수량(qty)은 12-03 밤 결정으로 기록 표에만 두고,
-- 공개 화면에는 비중(%)으로만 나간다(수량 자체는 로그인한 도구에서만 보인다).
-- 계획: 종목마다 '살아 있는' 한 줄. 예: KLAC · 진입 150 · 손절 135 · 익절 180 · 기다림
CREATE TABLE IF NOT EXISTS trade_plan (
	id		bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	cik		bigint NOT NULL REFERENCES company(cik),
	entry	numeric NOT NULL CHECK (entry > 0),
	stop	numeric NOT NULL CHECK (stop > 0),
	target	numeric NOT NULL,
	reason	text,
	status	text NOT NULL DEFAULT 'waiting' CHECK (status in ('waiting', 'holding', 'closed')),
	created	date NOT NULL,
	closed	date,
	-- 손절 < 진입은 여기서 막지 않는다: 보유 중에 손절을 진입가 위로 올릴 수 있어서(파이썬이 상태를 보고 검사)
	CHECK (stop < target AND entry < target)
);
-- 한 회사에 끝나지 않은 계획은 하나만
CREATE UNIQUE INDEX IF NOT EXISTS trade_plan_one_open ON trade_plan (cik) WHERE status <> 'closed';

-- 기록: 일이 생길 때마다 한 줄. 고치거나 지우지 않는다
-- 예: 12-05 change {"stop": ["135", "140"]} "추세 확인" / 12-08 buy 151 / 12-20 sell 178
CREATE TABLE IF NOT EXISTS trade_plan_event (
	id			bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	plan_id		bigint NOT NULL REFERENCES trade_plan(id),
	happened	date NOT NULL,
	kind		text NOT NULL CHECK (kind in ('set', 'change', 'buy', 'sell')),
	changes		jsonb,		-- set · change: {"칸": [옛 값, 새 값]} (set은 옛 값이 null)
	price		numeric,	-- buy · sell: 체결가
	note		text,
	CHECK ((kind in ('buy', 'sell')) = (price IS NOT NULL))
);
-- 나눠 사기 · 나눠 팔기(12-03 밤): 체결마다 한 줄. qty 수량(비공개), ref 증권사 주문번호(같은 체결을 두 번 적지 않게)
ALTER TABLE trade_plan_event ADD COLUMN IF NOT EXISTS qty numeric CHECK (qty > 0);
ALTER TABLE trade_plan_event ADD COLUMN IF NOT EXISTS ref text;
CREATE UNIQUE INDEX IF NOT EXISTS trade_plan_event_ref ON trade_plan_event (plan_id, ref) WHERE ref IS NOT NULL;

-- 마일스톤 4: 원인 사슬 타임라인. 지표 · 사건 · 주장. 모든 줄에 '알려진 날'이 있어 과거 어느 시점으로도 걸러 볼 수 있다.
-- 지표: 한 줄 = 한 시계열. 예: brent · 브렌트유 · 달러 · EIA
CREATE TABLE IF NOT EXISTS series (
	id		text PRIMARY KEY,
	name	text NOT NULL,
	unit	text NOT NULL,
	source	text NOT NULL,		-- 원자료를 낸 곳(EIA · BLS · 연준)
	url		text NOT NULL
);
-- 값: period 그 값이 가리키는 날(월간은 그 달 1일), known 세상에 알려진 날(3월 물가는 4월 10일)
CREATE TABLE IF NOT EXISTS observation (
	series_id	text NOT NULL REFERENCES series(id),
	period		date NOT NULL,
	value		numeric NOT NULL,
	known		date NOT NULL,
	PRIMARY KEY (series_id, period)
);
-- 사건: 날짜가 박힌 사실 하나. fomc 연준 결정 · cpi 물가 발표 · news 손으로 넣은 사건(제목 + 링크만) · law 연준법 조문(목표)
-- series_id: 화면에서 이 사건이 놓일 지표 줄(연준 결정은 기준금리 줄). 없으면 맨 위 사건 줄
CREATE TABLE IF NOT EXISTS event (
	id			bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	key			text NOT NULL UNIQUE,	-- 예: fomc-2026-06-17 · cpi-2026-03 · news-2026-03-01-1
	kind		text NOT NULL CHECK (kind in ('fomc', 'cpi', 'news', 'law')),
	happened	date NOT NULL,
	known		date NOT NULL,
	title		text NOT NULL,
	source		text NOT NULL,
	url			text NOT NULL,
	series_id	text REFERENCES series(id),
	read_at		date					-- 이 문서에서 주장을 이미 뽑았으면 그날(두 번 뽑지 않게)
);
-- 주장: "A가 B로 이어졌다"고 출처가 말한 것. 양 끝은 사건이거나 지표. AI는 새 점을 만들지 못한다(있는 것끼리만 잇는다)
-- kind: cause 원인이라고 말함 · mention 언급만 함("영향은 불확실")
-- verified: 인용문이 원문에 글자 그대로 있는 것을 확인했는가(손으로 넣은 기사 주장은 false)
CREATE TABLE IF NOT EXISTS claim (
	id			bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	from_event	bigint REFERENCES event(id),
	from_series	text REFERENCES series(id),
	to_event	bigint REFERENCES event(id),
	to_series	text REFERENCES series(id),
	kind		text NOT NULL CHECK (kind in ('cause', 'mention')),
	stated		date NOT NULL,			-- 출처가 그렇게 말한 날. 그 전 시점의 그림에는 이 선이 없다
	quote		text,
	verified	boolean NOT NULL,
	source		text NOT NULL,
	url			text NOT NULL,
	extracted_by text,
	CHECK (num_nonnulls(from_event, from_series) = 1 AND num_nonnulls(to_event, to_series) = 1),
	CHECK (NOT verified OR quote IS NOT NULL),
	UNIQUE NULLS NOT DISTINCT (from_event, from_series, to_event, to_series, url)
);

-- 마일스톤 5: 선의 세기. 3 직접 원인 · 2 여러 원인 중 하나 · 1 언급만(kind = mention). 옛 줄은 비어 있을 수 있다
ALTER TABLE claim ADD COLUMN IF NOT EXISTS strength smallint CHECK (strength BETWEEN 1 AND 3);
-- 연준 쪽 선 넓히기: 연준법 조문도 사건으로 둔다(이미 만든 DB의 검사 조건도 바꾼다)
ALTER TABLE event DROP CONSTRAINT IF EXISTS event_kind_check;
ALTER TABLE event ADD CONSTRAINT event_kind_check CHECK (kind in ('fomc', 'cpi', 'news', 'law'));
-- 회사가 10-K에서 "이 지표에 영향받는다"고 쓴 것(지표 → 회사). 인용문은 원문에 그대로 있는 것만
CREATE TABLE IF NOT EXISTS exposure (
	cik			bigint NOT NULL REFERENCES company(cik),
	series_id	text NOT NULL REFERENCES series(id),
	strength	smallint NOT NULL CHECK (strength BETWEEN 1 AND 3),
	quote		text NOT NULL,
	accession	text NOT NULL REFERENCES filing(accession),
	extracted_by	text NOT NULL,
	PRIMARY KEY (cik, series_id, accession)
);

-- 마일스톤 6: 바깥 사건(위키백과 '오늘의 사건'에서 고른 줄). quote: 받은 날의 그 줄 원문, via: 그 줄이 있던 날짜 페이지
ALTER TABLE event ADD COLUMN IF NOT EXISTS quote text;
ALTER TABLE event ADD COLUMN IF NOT EXISTS via text;
ALTER TABLE event ADD COLUMN IF NOT EXISTS minutes_read date;	-- fomc: 그 회의 의사록에서 주장을 뽑은 날(flow.read_minutes, 두 번 읽지 않게)
-- 이미 읽은 날(두 번 받지 않게)
CREATE TABLE IF NOT EXISTS news_day (
	day			date PRIMARY KEY,
	read_at		date NOT NULL
);

-- 마일스톤 8-가: 일반 뉴스 제목(GDELT 기사 목록)에서 스스로 찾는 이야기 노드.
-- 낱말 건수: 그날 경제 매체 제목에 그 낱말(한 낱말 또는 두 낱말 묶음)이 몇 건 나왔나. 5건 이상만 적는다. 예: coreweave · 10-14 · 22
CREATE TABLE IF NOT EXISTS term_day (
	term	text NOT NULL,
	day		date NOT NULL,
	n		int NOT NULL,
	PRIMARY KEY (term, day)
);
CREATE INDEX IF NOT EXISTS term_day_day ON term_day (day);
-- 이야기: 튄 낱말 묶음 하나. lead 대표 낱말(건수를 따라가는 낱말), base 생기기 전 9일의 최대 건수(고정: 살려 둘지를 이 값과 비교한다)
-- 크기 · 사라짐은 적지 않는다(term_day로 그날그날 계산). ciks · tickers: 묶인 낱말이 SEC 상장사 이름이거나 그날 제목의 절반 이상에 이름이 나온 상장사(없으면 빈 줄)
CREATE TABLE IF NOT EXISTS story (
	id		bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	lead	text NOT NULL,
	terms	text[] NOT NULL,
	opened	date NOT NULL,
	base	int NOT NULL,
	ciks	bigint[] NOT NULL DEFAULT '{}',
	tickers	text[] NOT NULL DEFAULT '{}',
	closed	date,					-- 같은 낱말로 다른 일이 시작된 날(그날부터 이 이야기는 빠진다)
	UNIQUE (lead, opened)
);
-- 이야기에 붙는 날짜별 한 줄. 지우지 않고, 고치는 것은 하루 마감 때 그날 줄을 하루 전체 제목으로 다시 쓰는 한 번뿐이다(p는 그대로).
-- title 우리말 한 줄, headline 원제목, source 매체, n 그날 대표 낱말 건수
-- p: 이어 붙일 때 AI가 "같은 이야기"라고 답한 확률(첫 줄은 비어 있다)
CREATE TABLE IF NOT EXISTS story_line (
	story_id	bigint NOT NULL REFERENCES story(id),
	day			date NOT NULL,
	title		text NOT NULL,
	headline	text NOT NULL,
	source		text NOT NULL,
	url			text NOT NULL,
	n			int NOT NULL,
	p			numeric,
	extracted_by text,
	PRIMARY KEY (story_id, day)
);
-- 하루 여러 제목 · 선을 AI 판단으로(2026-12-07). more: 대표 제목 말고 서로 다른 사실을 말하는 제목 최대 2개 [{"headline", "source", "url"}]
-- tied: 이 줄의 제목(0 = 대표, 1부터 more)이 값 · 움직임을 직접 말하는 지표 {"series:btc": 0}. 둘 다 NULL = 아직 고르지 않음
ALTER TABLE story_line ADD COLUMN IF NOT EXISTS more jsonb;
ALTER TABLE story_line ADD COLUMN IF NOT EXISTS tied jsonb;
-- 10-K 인용이 정말 그 지표에 회사가 영향받는다고 말하는지 AI 판정. NULL = 판정 전(화면에 안 나간다), true만 선
ALTER TABLE exposure ADD COLUMN IF NOT EXISTS verdict boolean;
-- 15분마다(2026-12-07): 오늘(UTC) 지금까지 센 건수는 잠정(partial). UTC 자정 + 20분이 지난 첫 실행이 그날 전체를 다시 받아 확정 건수로 바꾼다
ALTER TABLE term_day ADD COLUMN IF NOT EXISTS partial boolean NOT NULL DEFAULT false;
-- 줄의 n을 센 낱말(이야기에 붙은 묶음의 대표 낱말일 수 있다). 마감 때 같은 낱말로 다시 센다. NULL = 15분마다 전에 쓴 줄(이야기의 대표 낱말)
ALTER TABLE story_line ADD COLUMN IF NOT EXISTS term text;
-- 받은 GDELT 분 파일(다시 받지 않게)과 그 안의 제목(i: 파일 안 순서). 어제 것까지만 둔다. 예: 2026-12-07 05:31 · 0 · cnbc.com · 'CoreWeave …' · https://…
CREATE TABLE IF NOT EXISTS gal_minute (minute timestamp PRIMARY KEY);
CREATE TABLE IF NOT EXISTS gal_row (
	minute	timestamp NOT NULL,
	i		int NOT NULL,
	domain	text NOT NULL,
	title	text NOT NULL,
	url		text NOT NULL,
	PRIMARY KEY (minute, i)
);
-- 이야기를 만들며 그날 AI에게 물은 것과 답(같은 질문은 하루 한 번). kind: one(한 사건인지, key 묶음의 대표 낱말) ·
-- same(대표 낱말이 다시 튄 이야기가 후속인지) · new(새 사실이 있는지, key 이야기 id) · join(묶음이 이야기의 후속인지, key 'id:대표 낱말') ·
-- pair(같은 날 두 묶음, key 두 대표 낱말). one 말고는 하루 MAX_ASK번까지
CREATE TABLE IF NOT EXISTS story_ask (
	day		date NOT NULL,
	kind	text NOT NULL,
	key		text NOT NULL,
	yes		boolean NOT NULL,
	p		numeric,
	PRIMARY KEY (day, kind, key)
);

-- 마일스톤 9: 관심 종목. 매일 `onto refresh`가 켜진 줄의 회사만 공시를 받는다.
-- 빼기는 active = false(수집만 멈춘다. 모은 자료는 남는다). 예: 319201 · 2026-12-05 · '장비주 대표' · true
CREATE TABLE IF NOT EXISTS watch (
	cik		bigint PRIMARY KEY REFERENCES company(cik),
	added	date NOT NULL,
	note	text,
	active	boolean NOT NULL DEFAULT true
);

-- 마일스톤 10: AI가 매일 묻고 답한 것(공개 화면 /ask). 하루에 소재 번호(n)마다 한 줄, 쌓기만 한다.
-- steps: 일어난 차례대로 [{"text"} | {"tool", "input", "output"}]. sources: 도구가 돌려준 링크만(코드가 대조)
CREATE TABLE IF NOT EXISTS ask (
	day			date NOT NULL,
	n			smallint NOT NULL,
	subject		jsonb NOT NULL,
	question	text NOT NULL,
	steps		jsonb NOT NULL,
	answer		text NOT NULL,
	sources		jsonb NOT NULL,
	model		text,
	PRIMARY KEY (day, n)
);

-- 마일스톤 11: 내 종목 한 장(/plans 맨 위). `onto sync-kis`가 KIS 잔고 · 일별 종가로 계산한 %만 하루 한 줄(다시 돌리면 덮어쓴다).
-- body: kis.portfolio의 결과(비중(주식 + 달러 현금) · 최근 거래일 등락 · 평단 대비 · 손절까지 · 쏠림 · 같이 움직이는 짝 · 마지막 종가 날).
-- 수량 · 금액 · 가격은 적지 않는다
CREATE TABLE IF NOT EXISTS portfolio_day (
	day		date PRIMARY KEY,
	body	jsonb NOT NULL,
	made	timestamptz NOT NULL DEFAULT now()
);
-- 앞으로 정해진 날(지난 사실이 아니라 event와 따로 둔다). kind 'fomc': 연준 일정 페이지의 회의 결정일(flow-sync가 넣는다)
CREATE TABLE IF NOT EXISTS upcoming (
	kind	text NOT NULL,
	day		date NOT NULL,
	title	text NOT NULL,
	url		text NOT NULL,
	PRIMARY KEY (kind, day)
);
-- 크론 결과(health.recorded): 작업 · 날짜마다 마지막 한 줄. note: 성공이면 요약, 실패면 오류 원문(공개하지 않는다).
-- job 'check'(onto check)의 note는 코드가 만든 문제 줄들(줄바꿈으로)이라 /plans 맨 아래에 그대로 나간다
CREATE TABLE IF NOT EXISTS job_run (
	job		text NOT NULL,
	day		date NOT NULL,
	ok		boolean NOT NULL,
	note	text,
	at		timestamptz NOT NULL DEFAULT now(),
	PRIMARY KEY (job, day)
);

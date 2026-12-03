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

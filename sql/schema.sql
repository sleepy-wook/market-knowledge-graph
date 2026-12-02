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
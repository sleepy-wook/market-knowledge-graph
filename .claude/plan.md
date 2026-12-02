# 마일스톤 1: KLAC 하나로 처음부터 끝까지 (2026-12-02 확정)

폰 Claude 앱에서 KLAC의 최근 공시(1) · 임원 매매(3) · 큰 고객(5)을 물으면 내 MCP가 출처 링크 달린 답을 돌려준다.

## 역할 (12-02: 핵심은 사용자 → 12-03 사용자 결정: 표 설계는 사용자, 파이썬은 Claude가 쓰고 설명)
| 과제 | 누가 | 파일 | 시작할 때 |
|---|---|---|---|
| 0 뼈대 · 녹화 · 시험 | Claude (끝남) | pyproject, tests/, tests/fixtures/ | - |
| 1 표 설계 | 사용자 (끝남 12-03) | sql/schema.sql | - |
| 2 Postgres 설치 | 사용자(Claude 안내) | .env(ONTO_DSN · ONTO_TEST_DSN) | 둘 다 PostgreSQL 18(사용자 결정 12-02). 이 PC는 17을 지우고 18을 5432에, 운영은 집 서버(apt) + 매일 pg_dump |
| 3 SEC 받기 · 읽기 · 넣기 | Claude (끝남 12-03) | sec.py, parse.py, ingest.py | - |
| 4 고객 뽑기 · 인용 검증 | Claude (끝남 12-03) | extract.py, ingest.py | - |
| 5 읽기 SQL + MCP 도구 | Claude: 읽기 SQL 끝남 12-03, MCP 남음(시험 먼저) | queries.py, MCP | - |
| 6 서버 배포 · 폰 연결 | Claude | mcp.wookie.me와 같은 방식(GitHub 로그인 · 터널 · 커넥터), 주소는 따로 | - |
SQL · 표 개념은 쉬운 예시로 설명하고, 파이썬은 Claude가 쓴 뒤 무엇을 했는지 짧게 설명.

## 안 하는 것
매크로 · 기억 쓰기 도구 · XBRL 재무 · GLEIF · TSMC 6-K · 뉴스, 체험판 웹 · 사무실 캐릭터, 옛 프로젝트 정리

## 조심할 곳
이름 바뀐 회사(KLA-Tencor), 고객 TSMC는 노드만(공시 안 받음) + SEC 이름 'CO LTD'와 맞추기, 옛 Form 4엔 10b5-1 칸 없음(None),
숫자와 %가 다른 태그('19</span>%'), 인용 실패는 버리지 않고 거절 기록, 분할 직후 가격(149달러) 그대로

## 수용 기준
- M1 `uv run pytest -q` 통과(todo가 아닌 시험 전부)
- M2 녹화 응답으로 add KLAC → 공시 120 · Form 4 거래 9, 두 번째 실행 새 줄 0 (test_ingest)
- M3 Wallace 11-10 매도 72,014주 @149.02, 10b5-1 true (test_parse)
- M4 KLAC has_customer TSMC(cik 1046179) 인용이 원문에 있음, 지어낸 인용은 거절 (test_extract · test_ingest)
- M5 MCP 도구 4개가 위 사실을 출처 url과 함께(과제 5에서 시험 추가)
- M6 MANUAL 폰 Claude 앱에서 1 · 3 · 5번 질문에 출처 달린 답
- 끝: 모든 todo 표시가 사라지고 M1 통과

## 따로 (지울 때 다시 확인)
옛 가격 데이터 삭제(사용자 결정 12-02): 옛 프로젝트 cron을 멈추는 단계에서 목록을 다시 보여 주고 지움

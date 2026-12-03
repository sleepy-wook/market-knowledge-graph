# 마일스톤 1: KLAC 하나로 처음부터 끝까지 (2026-12-02 확정)

폰 Claude 앱에서 KLAC의 최근 공시(1) · 임원 매매(3) · 큰 고객(5)을 물으면 내 MCP가 출처 링크 달린 답을 돌려준다.

## 역할 (12-02: 핵심은 사용자 → 12-03 사용자 결정: 표 설계는 사용자, 파이썬은 Claude가 쓰고 설명)
| 과제 | 누가 | 파일 | 시작할 때 |
|---|---|---|---|
| 0 뼈대 · 녹화 · 시험 | Claude (끝남) | pyproject, tests/, tests/fixtures/ | - |
| 1 표 설계 | 사용자 (끝남 12-03) | sql/schema.sql | - |
| 2 Postgres 설치 | 끝남: 이 PC는 사용자(12-02), 집 서버는 Claude(12-03) | .env | 둘 다 18. 서버는 로컬 소켓만(`postgresql:///onto`, 비밀번호 없음), 매일 03:30 pg_dump 7일 보관(`deploy/backup.sh`, 같은 디스크) |
| 3 SEC 받기 · 읽기 · 넣기 | Claude (끝남 12-03) | sec.py, parse.py, ingest.py | - |
| 4 고객 뽑기 · 인용 검증 | Claude (끝남 12-03) | extract.py, ingest.py | - |
| 5 읽기 SQL + MCP 도구 | Claude (끝남 12-03) | queries.py, mcp_server.py, test_mcp.py | - |
| 6 서버 배포 · 폰 연결 | 끝남(12-03): Claude가 배포, 사용자가 OAuth 앱 · 커넥터 · 폰 확인 | 서버 ~/wook-ontology(GitHub 없이 bundle로 복사), deploy/onto-mcp.service | - |
SQL · 표 개념은 쉬운 예시로 설명하고, 파이썬은 Claude가 쓴 뒤 무엇을 했는지 짧게 설명.

## 끝남 (2026-12-03 저녁)
M1~M6 모두 통과. 폰 Claude 앱에서 KLAC 공시 · 임원 매매 · 큰 고객이 SEC 링크와 함께 나오는 것을 사용자가 확인.
- 주소: `https://stock.wookie.me/mcp`(사용자 결정: 옛 주소 대신 이 주소, 옛 공개 사이트는 내림). 로그인 없이 401, GitHub OAuth 앱 `wook-ontology`
- 서버: systemd `onto-mcp`(127.0.0.1:8101), 터널 stock.wookie.me → 8101, 옛 `stock-site` 서비스는 멈추고 꺼 둠(지우지 않음)
- 매일 03:30 백업, 임시 DB에 되살려 줄 수 일치 확인
다음: `.claude/plan-m2-draft.md`를 `/wook-plan`으로 다듬어 이 파일을 바꾼다. 큰 그림은 `docs/product.md`.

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

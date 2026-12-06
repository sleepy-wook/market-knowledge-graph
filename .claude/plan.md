# FOMC 의사록 읽기 (2026-12-06 확정)

사용자: "Fomc의사록도". 성명문 읽기(flow.py)와 같은 방식으로, 의사록이 직접 말한 연결만 인용 + 링크로 잇는다. AI는 중요도를 매기지 않는다.

## 범위
- 일정 페이지(fomccalendars.htm)에서 회의별 의사록 HTML 주소와 발표일("Released November 18, 2026")을 읽는다. 2022년부터, 발표된 것만
- 의사록마다 AI(Haiku, 성명과 같은 모델)가 항목 사이 연결을 뽑는다. 항목: 그 회의의 결정(decision), cpi, cpi_energy, brent, unrate, dollar, y2, y10, 발표 전 180일 뉴스 사건
- 거르기는 성명과 같다: 없는 항목 · 같은 끝 · 세기 이상 · 300자 넘거나 원문에 그대로 없는 인용은 버린다
- 연결: source "연준 의사록", url 의사록 주소, stated 의사록 발표일(회의일 아님)
- 읽은 표시: event에 minutes_read 칸(fomc 사건 줄). 새 점을 만들지 않는다

## 범위 밖
성명 읽기 변경, 화면 변경, 의사록 요약 · 중요도, 경제전망(SEP), 연설, 이야기 회사의 공시 받기

## 예외
- 의사록이 아직 없는 회의는 건너뛴다
- 발표일을 못 읽은 의사록은 건너뛴다(날짜를 추측하지 않는다)
- 연결 0건인 의사록도 다시 읽지 않는다

## 수용 기준 (`uv run pytest -q` · `uv run ruff check src tests`)
1. 저장해 둔 일정 페이지에서 회의일 → (의사록 주소, 발표일)을 읽는다 (`tests/test_flow.py`)
2. 가짜 AI로 sync하면 의사록 연결이 source "연준 의사록" · 의사록 url · stated=발표일로 들어가고 decision은 그 회의 사건에 붙는다 (`tests/test_flow.py`)
3. 원문에 없는 인용 · 없는 항목은 버려져 rejected로 센다 (`tests/test_flow.py`)
4. 두 번 돌려도 연결 수 · AI 호출 수가 늘지 않는다. 0건 의사록도 다시 읽지 않는다 (`tests/test_flow.py`)
5. flow_asof(발표 전날)에는 의사록 연결이 없고 발표일에는 있다 (`tests/test_flow.py`)
6. MANUAL: 서버에서 실제 토큰 수로 비용을 보여 주고 허락받은 뒤 돌려, 의사록 연결이 생겼는지 쿼리로 확인

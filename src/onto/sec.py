"""SEC EDGAR에서 받기. (과제 3: 사용자)

규칙: 초당 10회 이하, 연락처가 든 User-Agent(.env의 SEC_USER_AGENT).
테스트는 진짜 네트워크 대신 fetch(url) -> bytes 함수를 넘긴다. 그래서 받는 쪽(ingest)은
URL만 만들고 실제 요청은 fetch에 맡긴다.
"""

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"


def submissions_url(cik: int) -> str:
    """예: 319201 -> https://data.sec.gov/submissions/CIK0000319201.json"""
    raise NotImplementedError("과제 3")


def archive_url(cik: int, accession: str, document: str) -> str:
    """예: (319201, '0000319201-26-000027', 'klac-20260630.htm')
    -> https://www.sec.gov/Archives/edgar/data/319201/000031920126000027/klac-20260630.htm
    Form 4의 primaryDocument는 'xslF345X06/ownership.xml'처럼 보기용 경로가 붙어 온다 → 원본 XML은 앞부분을 뗀 주소."""
    raise NotImplementedError("과제 3")


class SecClient:
    """진짜 네트워크용 fetch. SecClient(user_agent)(url) -> bytes.
    - 초당 10회를 넘지 않게 요청 사이 간격을 둔다
    - 429·5xx면 잠깐 쉬고 몇 번 다시 시도, 404 등은 바로 오류
    """

    def __init__(self, user_agent: str, per_second: float = 8.0):
        raise NotImplementedError("과제 3")

    def __call__(self, url: str) -> bytes:
        raise NotImplementedError("과제 3")

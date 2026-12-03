"""SEC EDGAR에서 받기.

규칙: 초당 10회 이하, 연락처가 든 User-Agent(.env의 SEC_USER_AGENT).
테스트는 진짜 네트워크 대신 fetch(url) -> bytes 함수를 넘긴다. 그래서 받는 쪽(ingest)은
URL만 만들고 실제 요청은 fetch에 맡긴다.
"""

import time

import requests

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"


def submissions_url(cik: int) -> str:
    """예: 319201 -> https://data.sec.gov/submissions/CIK0000319201.json"""
    return f"https://data.sec.gov/submissions/CIK{cik:010d}.json"


def raw_document(document: str) -> str:
    """'xslF345X06/ownership.xml'처럼 SEC 보기용 경로가 앞에 붙은 이름에서 원본 파일 이름만 남긴다."""
    head, sep, rest = document.partition("/")
    return rest if sep and head.startswith("xsl") else document


def archive_url(cik: int, accession: str, document: str) -> str:
    """예: (319201, '0000319201-26-000027', 'klac-20260630.htm')
    -> https://www.sec.gov/Archives/edgar/data/319201/000031920126000027/klac-20260630.htm
    Form 4의 primaryDocument는 'xslF345X06/ownership.xml'처럼 보기용 경로가 붙어 온다 → 원본 XML은 앞부분을 뗀 주소."""
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{raw_document(document)}"


class SecClient:
    """진짜 네트워크용 fetch. SecClient(user_agent)(url) -> bytes.
    - 초당 10회를 넘지 않게 요청 사이 간격을 둔다
    - 429·5xx면 잠깐 쉬고 몇 번 다시 시도, 404 등은 바로 오류
    """

    def __init__(self, user_agent: str | None, per_second: float = 8.0, tries: int = 4):
        """user_agent가 None이면 requests 기본 이름표(python-requests/x.y)를 그대로 보낸다."""
        self.session = requests.Session()
        self.session.headers.update({"Accept-Encoding": "gzip, deflate"})
        if user_agent:
            self.session.headers["User-Agent"] = user_agent
        self.gap = 1.0 / per_second
        self.tries = tries
        self._last = 0.0

    def __call__(self, url: str) -> bytes:
        for attempt in range(self.tries):
            wait = self._last + self.gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            r = self.session.get(url, timeout=30)
            if (r.status_code == 429 or r.status_code >= 500) and attempt < self.tries - 1:
                time.sleep(2**attempt)
                continue
            r.raise_for_status()
            return r.content
        raise AssertionError("unreachable")

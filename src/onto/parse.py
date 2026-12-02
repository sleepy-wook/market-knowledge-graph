"""SEC 응답을 파이썬 값으로. 네트워크 · DB와 무관한 순수 함수. (과제 3: 사용자)"""

def parse_submissions(data: dict) -> tuple[dict, list[dict]]:
    """submissions JSON -> (회사, 공시 목록).

    회사: {"cik": int, "name": str, "tickers": [str], "former_names": [str]}
    공시 하나: {"accession": str, "form": str, "filed": date, "items": [str], "document": str, "url": str}
      - items: "2.02,9.01" -> ["2.02", "9.01"], 빈 문자열이면 []
      - url: 원본 문서 주소(sec.archive_url)
    """
    raise NotImplementedError("과제 3")


def parse_form4(xml: bytes) -> list[dict]:
    """Form 4 원본 XML -> 거래 목록(nonDerivativeTransaction 하나당 하나).

    거래 하나: {"owner": str, "title": str, "code": str, "shares": float, "price": float | None,
               "date": date, "plan_10b5_1": bool | None}
      - title: officerTitle, 없고 이사면 "Director"
      - plan_10b5_1: <aff10b5One>이 없으면(옛 양식) None — False와 다르다
    """
    raise NotImplementedError("과제 3")


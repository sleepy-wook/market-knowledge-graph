"""SEC 응답을 파이썬 값으로. 네트워크 · DB와 무관한 순수 함수."""

import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal

from onto.sec import archive_url, raw_document


def parse_submissions(data: dict) -> tuple[dict, list[dict]]:
    """submissions JSON -> (회사, 공시 목록).

    회사: {"cik": int, "name": str, "tickers": [str], "former_names": [str],
           "former": [{"name", "valid_from": date, "valid_to": date | None}]}
    공시 하나: {"accession": str, "form": str, "filed": date, "items": [str], "document": str, "url": str}
      - items: "2.02,9.01" -> ["2.02", "9.01"], 빈 문자열이면 []
      - document: 원본 파일 이름(Form 4의 보기용 경로 'xslF345X06/'는 뗀다)
      - url: 원본 문서 주소(sec.archive_url)
    """
    cik = int(data["cik"])
    former = [
        {"name": f["name"], "valid_from": _day(f["from"]), "valid_to": _day(f.get("to"))}
        for f in data.get("formerNames", [])
    ]
    company = {
        "cik": cik,
        "name": data["name"],
        "tickers": list(data.get("tickers", [])),
        "former_names": [f["name"] for f in former],
        "former": former,
    }
    r = data["filings"]["recent"]
    filings = []
    for acc, form, filed, items, doc in zip(
        r["accessionNumber"], r["form"], r["filingDate"], r["items"], r["primaryDocument"], strict=True
    ):
        filings.append(
            {
                "accession": acc,
                "form": form,
                "filed": date.fromisoformat(filed),
                "items": [i.strip() for i in items.split(",") if i.strip()],
                "document": raw_document(doc),
                "url": archive_url(cik, acc, doc),
            }
        )
    return company, filings


def _day(s: str | None) -> date | None:
    """'1997-09-10T04:00:00.000Z' -> date(1997, 9, 10)"""
    return date.fromisoformat(s[:10]) if s else None


def _text(el: ET.Element, path: str) -> str | None:
    """빈칸이나 공백뿐이면 None."""
    v = el.findtext(path)
    return v.strip() or None if v is not None else None


def _flag(v: str | None) -> bool | None:
    return None if v is None else v.lower() in ("true", "1")


def parse_form4(xml: bytes) -> list[dict]:
    """Form 4 원본 XML -> 거래 목록(nonDerivativeTransaction 하나당 하나).

    거래 하나: {"seq": int, "owner_name": str, "owner_cik": int, "title": str | None, "code": str,
               "shares": Decimal, "price": Decimal | None, "traded": date, "plan_10b5_1": bool | None}
      - seq: 이 Form 4 안에서 몇 번째 거래인지(1부터, XML에 나온 순서)
      - title: officerTitle, 없고 이사면 "Director", 둘 다 아니면 None(예: 지분 10% 넘는 대주주)
      - shares · price: 정확한 10진수(Decimal). 가격 칸이 없는 거래(증여 등)는 None — 0과 다르다
      - plan_10b5_1: <aff10b5One>이 없으면(옛 양식) None — False와 다르다
    공동 보고자가 여럿이면 첫 번째 사람으로 적는다.
    """
    root = ET.fromstring(xml)
    owner = root.find("reportingOwner")
    rel = owner.find("reportingOwnerRelationship")
    title = _text(rel, "officerTitle")
    if title is None and _flag(_text(rel, "isDirector")):
        title = "Director"
    who = {
        "owner_name": _text(owner, "reportingOwnerId/rptOwnerName"),
        "owner_cik": int(_text(owner, "reportingOwnerId/rptOwnerCik")),
        "title": title,
    }
    plan = _flag(_text(root, "aff10b5One"))

    trades = []
    for seq, t in enumerate(root.iterfind("nonDerivativeTable/nonDerivativeTransaction"), start=1):
        price = _text(t, "transactionAmounts/transactionPricePerShare/value")
        trades.append(
            {
                "seq": seq,
                **who,
                "code": _text(t, "transactionCoding/transactionCode"),
                "shares": Decimal(_text(t, "transactionAmounts/transactionShares/value")),
                "price": Decimal(price) if price is not None else None,
                "traded": date.fromisoformat(_text(t, "transactionDate/value")[:10]),
                "plan_10b5_1": plan,
            }
        )
    return trades

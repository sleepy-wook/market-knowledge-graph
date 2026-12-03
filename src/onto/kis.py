"""선택 부품: 한국투자증권(KIS) 잔고 · 체결 내역을 읽어 '샀다 · 팔았다'를 자동으로 적는다.

핵심(plans.py)은 KIS 없이 말로 적는 것만으로 돈다. 이 파일은 KIS 키가 있는 사람만 쓴다(`onto sync-kis`).
읽기 전용이다: 잔고(TTTS3012R)와 주문체결내역(TTTS3035R)만 부르고 주문 API는 없다.
수량은 평균 단가를 내고 '다 팔았는지' 보는 데만 쓰고 DB에 넣지 않는다.

규칙
- 계획이 기다림인데 잔고에 그 종목이 있다 → 계획을 정한 날 이후 매수 체결의 평균 단가로 '샀음'
  (체결을 못 찾으면: 계획보다 먼저 산 것 → 잔고의 평균 매입가)
- 계획이 보유인데 잔고에서 완전히 사라졌다 → 산 날 이후 매도 체결의 평균 단가로 '팔았음'
  (일부만 팔면 아직 보유. 매도 체결을 못 찾으면 적지 않고 알린다)
- 계획이 없는 종목은 건드리지 않는다
"""

import json
import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import requests

from onto import plans

DOMAIN = "https://openapi.koreainvestment.com:9443"
NOTE = "KIS 자동 기록"


class KisClient:
    """토큰 파일은 {"access_token", "expires_at"(ISO)} 모양. 다른 프로그램(주식 MCP)과 같은 파일을 쓰면 발급이 늘지 않는다."""

    def __init__(self, app_key: str, app_secret: str, account_no: str, token_file: Path, http=requests):
        self.key, self.secret, self.account, self.token_file, self.http = app_key, app_secret, account_no, token_file, http

    @classmethod
    def from_env(cls) -> "KisClient":
        if os.environ.get("ONTO_KIS_ENV"):  # 키를 두 군데 적지 않게: 이미 키가 든 다른 .env에서 KIS_ 줄만 읽는다
            for line in Path(os.environ["ONTO_KIS_ENV"]).read_text(encoding="utf-8").splitlines():
                k, sep, v = line.partition("=")
                if sep and k.strip().startswith("KIS_"):
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        missing = [k for k in ("KIS_APP_KEY", "KIS_APP_SECRET", "KIS_ACCOUNT_NO") if not os.environ.get(k)]
        if missing:
            raise SystemExit(f"KIS 값이 없다: {', '.join(missing)}. 값은 출력하지 않는다")
        token_file = Path(os.environ.get("ONTO_KIS_TOKEN_FILE", "kis_token.json"))
        return cls(os.environ["KIS_APP_KEY"], os.environ["KIS_APP_SECRET"], os.environ["KIS_ACCOUNT_NO"], token_file)

    def _token(self) -> str:
        try:
            t = json.loads(self.token_file.read_text())
            if datetime.now() < datetime.fromisoformat(t["expires_at"]) - timedelta(minutes=5):
                return t["access_token"]
        except (OSError, ValueError, KeyError):
            pass
        r = self.http.post(
            f"{DOMAIN}/oauth2/tokenP",
            headers={"content-type": "application/json"},
            json={"grant_type": "client_credentials", "appkey": self.key, "appsecret": self.secret},
            timeout=20,
        )
        r.raise_for_status()
        d = r.json()
        expires = datetime.now() + timedelta(seconds=d.get("expires_in", 86400))
        self.token_file.write_text(json.dumps({"access_token": d["access_token"], "expires_at": expires.isoformat()}))
        return d["access_token"]

    def _pages(self, path: str, tr_id: str, params: dict, max_pages: int = 50):
        params = {"CANO": self.account[:8], "ACNT_PRDT_CD": self.account[8:], **params}
        cont = ""
        for _ in range(max_pages):
            r = self.http.get(
                f"{DOMAIN}{path}",
                headers={
                    "authorization": f"Bearer {self._token()}",
                    "appkey": self.key,
                    "appsecret": self.secret,
                    "tr_id": tr_id,
                    "tr_cont": cont,
                },
                params=params,
                timeout=20,
            )
            r.raise_for_status()
            d = r.json()
            if d.get("rt_cd") != "0":
                raise RuntimeError(f"KIS 응답 오류: {d.get('msg1', '')}")
            yield d
            if r.headers.get("tr_cont") not in ("F", "M"):
                return
            params |= {"CTX_AREA_FK200": d.get("ctx_area_fk200", ""), "CTX_AREA_NK200": d.get("ctx_area_nk200", "")}
            cont = "N"
        raise RuntimeError("KIS 내역이 너무 많다. 기간을 줄여야 한다")

    def holdings(self) -> dict[str, Decimal]:
        """지금 가진 미국 종목 → 평균 매입가."""
        held = {}
        for ex in ("NASD", "NYSE", "AMEX"):  # NASD가 다른 거래소 보유분까지 주기도 한다 → 티커로 합친다
            p = {"OVRS_EXCG_CD": ex, "TR_CRCY_CD": "USD", "CTX_AREA_FK200": "", "CTX_AREA_NK200": ""}
            for page in self._pages("/uapi/overseas-stock/v1/trading/inquire-balance", "TTTS3012R", p):
                for r in page.get("output1", []):
                    if Decimal(r.get("ovrs_cblc_qty") or "0") > 0:
                        held[r["ovrs_pdno"].upper()] = Decimal(r.get("pchs_avg_pric") or "0")
        return held

    def fills(self, start: date, end: date) -> list[dict]:
        """체결된 주문, 오래된 것부터. 행: {"date", "side"('buy'|'sell'), "ticker", "qty", "price"}. 날짜는 현지 주문일."""
        p = {
            "PDNO": "%",
            "ORD_STRT_DT": start.strftime("%Y%m%d"),
            "ORD_END_DT": end.strftime("%Y%m%d"),
            "SLL_BUY_DVSN": "00",
            "CCLD_NCCS_DVSN": "01",
            "OVRS_EXCG_CD": "%",
            "SORT_SQN": "DS",
            "ORD_DT": "",
            "ORD_GNO_BRNO": "",
            "ODNO": "",
            "CTX_AREA_NK200": "",
            "CTX_AREA_FK200": "",
        }
        out = []
        for page in self._pages("/uapi/overseas-stock/v1/trading/inquire-ccnl", "TTTS3035R", p):
            for r in page.get("output", []):
                qty = Decimal(r.get("ft_ccld_qty") or "0")
                side = {"01": "sell", "02": "buy"}.get(r.get("sll_buy_dvsn_cd"))
                if qty > 0 and side:
                    out.append({
                        "date": datetime.strptime(r["ord_dt"], "%Y%m%d").date(),
                        "side": side,
                        "ticker": r["pdno"].upper(),
                        "qty": qty,
                        "price": Decimal(r["ft_ccld_unpr3"]),
                    })
        return out


def _avg(fills: list[dict]) -> Decimal:
    """수량으로 무게를 준 평균 단가(소수 넷째 자리까지)."""
    avg = (sum(f["qty"] * f["price"] for f in fills) / sum(f["qty"] for f in fills)).quantize(Decimal("0.0001"))
    return Decimal(format(avg.normalize(), "f"))  # 151.0000 → 151


def sync(conn, kis, today: date) -> list[str]:
    """살아 있는 계획을 KIS 잔고 · 체결과 맞춰 '샀음' · '팔았음'을 적는다. 한 일을 문장 목록으로 돌려준다.
    kis: holdings() -> {ticker: 평균 매입가}, fills(start, end) -> [...] 를 가진 것(시험은 가짜를 넘긴다)."""
    open_plans = conn.execute(
        "SELECT p.id, p.cik, p.status, p.created, c.ticker, "
        "(SELECT min(e.happened) FROM trade_plan_event e WHERE e.plan_id = p.id AND e.kind = 'buy') AS bought_on "
        "FROM trade_plan p JOIN company c ON c.cik = p.cik WHERE p.status <> 'closed' AND c.ticker IS NOT NULL "
        "ORDER BY p.id"
    ).fetchall()
    if not open_plans:
        return []
    held = kis.holdings()
    fills = kis.fills(min(p["created"] for p in open_plans), today)
    done = []
    for p in open_plans:
        t = p["ticker"].upper()
        since = p["bought_on"] or p["created"]
        mine = [f for f in fills if f["ticker"] == t and f["date"] >= since]
        buys = [f for f in mine if f["side"] == "buy"]
        sells = [f for f in mine if f["side"] == "sell"]
        if p["status"] == "waiting":
            if t in held:
                price, on, how = (_avg(buys), buys[0]["date"], NOTE) if buys else (held[t], today, f"{NOTE}(잔고 평균 매입가)")
                plans.record_trade(conn, p["cik"], "buy", price, on=on, note=how)
                done.append(f"{t} 샀음 {price} ({on})")
            elif buys and sells and sum(f["qty"] for f in sells) >= sum(f["qty"] for f in buys):  # 두 번 사이에 사고 다 팖
                plans.record_trade(conn, p["cik"], "buy", _avg(buys), on=buys[0]["date"], note=NOTE)
                plans.record_trade(conn, p["cik"], "sell", _avg(sells), on=sells[-1]["date"], note=NOTE)
                done.append(f"{t} 샀음 {_avg(buys)} → 팔았음 {_avg(sells)} ({sells[-1]['date']})")
        elif t not in held:
            if sells:
                plans.record_trade(conn, p["cik"], "sell", _avg(sells), on=sells[-1]["date"], note=NOTE)
                done.append(f"{t} 팔았음 {_avg(sells)} ({sells[-1]['date']})")
            else:
                done.append(f"{t} 잔고에 없는데 매도 체결을 못 찾음 → 적지 않음(말로 적어야 함)")
    return done

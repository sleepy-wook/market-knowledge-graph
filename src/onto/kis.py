"""선택 부품: 한국투자증권(KIS) 잔고 · 체결 내역을 읽어 '샀다 · 팔았다'를 자동으로 적는다.

핵심(plans.py)은 KIS 없이 말로 적는 것만으로 돈다. 이 파일은 KIS 키가 있는 사람만 쓴다(`onto sync-kis`).
읽기 전용이다: 잔고(TTTS3012R)와 주문체결내역(TTTS3035R)만 부르고 주문 API는 없다.
체결 하나가 기록 한 줄이 된다(날짜 · 체결가 · 수량 · 주문번호). 수량은 장부에만 남고 공개 화면에는 비중(%)으로 나간다.

규칙
- 계획이 기다림인데 잔고에 그 종목이 있다 → 지금 들고 있는 물량이 시작된 체결부터 하나씩 '샀음' · '팔았음'
  (시작은 잔고 수량에서 체결을 거꾸로 되짚어 0이 되는 곳. 계획보다 먼저 산 것도 실제 날짜로 들어간다.
   되짚어도 못 찾으면 잔고의 평균 매입가로 한 줄)
- 계획이 보유 → 그 뒤의 체결을 하나씩 적는다(추가 매수 · 일부 매도 · 다 팔면 끝남). 주문번호로 두 번 적지 않는다
- 말로 적어 수량을 모르는 계획 → 잔고에서 완전히 사라졌을 때만 매도 평균가로 '팔았음' 한 줄
- 잔고에 없는데 매도 체결을 못 찾으면 적지 않고 알린다. 계획이 없는 종목은 건드리지 않는다
- 하루 안에 다 안 채워진 주문은 그날 본 수량으로 적힌다(장 마감 뒤에 돌리는 것을 전제)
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
LOOKBACK = timedelta(days=365)  # 계획보다 먼저 산 물량의 시작을 찾으러 거슬러 가는 기간


class KisClient:
    """토큰 파일은 {"access_token", "expires_at"(ISO)} 모양. 다른 프로그램(주식 MCP)과 같은 파일을 쓰면 발급이 늘지 않는다."""

    def __init__(self, app_key: str, app_secret: str, account_no: str, token_file: Path, http=requests):
        self.key, self.secret, self.account, self.token_file, self.http = app_key, app_secret, account_no, token_file, http

    @classmethod
    def from_env(cls, env=None) -> "KisClient":
        """env: 설정(기본 os.environ). 다른 프로그램(허브)이 onto의 .env를 dict로 읽어 넘길 수도 있다. env는 고치지 않는다."""
        env = dict(os.environ if env is None else env)
        if env.get("ONTO_KIS_ENV"):  # 키를 두 군데 적지 않게: 이미 키가 든 다른 .env에서 KIS_ 줄만 읽는다
            for line in Path(env["ONTO_KIS_ENV"]).read_text(encoding="utf-8").splitlines():
                k, sep, v = line.partition("=")
                if sep and k.strip().startswith("KIS_"):
                    env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        missing = [k for k in ("KIS_APP_KEY", "KIS_APP_SECRET", "KIS_ACCOUNT_NO") if not env.get(k)]
        if missing:
            raise SystemExit(f"KIS 값이 없다: {', '.join(missing)}. 값은 출력하지 않는다")
        token_file = Path(env.get("ONTO_KIS_TOKEN_FILE") or "kis_token.json")
        return cls(env["KIS_APP_KEY"], env["KIS_APP_SECRET"], env["KIS_ACCOUNT_NO"], token_file)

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

    def holdings(self) -> dict[str, dict]:
        """지금 가진 미국 종목 → {"qty": 수량, "avg": 평균 매입가, "now": 현재가(KIS가 주는 값, 없으면 0)}."""
        held = {}
        for ex in ("NASD", "NYSE", "AMEX"):  # NASD가 다른 거래소 보유분까지 주기도 한다 → 티커로 합친다
            p = {"OVRS_EXCG_CD": ex, "TR_CRCY_CD": "USD", "CTX_AREA_FK200": "", "CTX_AREA_NK200": ""}
            for page in self._pages("/uapi/overseas-stock/v1/trading/inquire-balance", "TTTS3012R", p):
                for r in page.get("output1", []):
                    qty = Decimal(r.get("ovrs_cblc_qty") or "0")
                    if qty > 0:
                        avg, now = Decimal(r.get("pchs_avg_pric") or "0"), Decimal(r.get("now_pric2") or "0")
                        held[r["ovrs_pdno"].upper()] = {"qty": qty, "avg": avg, "now": now}
        return held

    def fills(self, start: date, end: date) -> list[dict]:
        """체결된 주문, 오래된 것부터. 날짜는 현지 주문일.
        행: {"date", "side"('buy'|'sell'), "ticker", "qty", "price", "ref"(주문일-주문번호)}"""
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
                        "ref": f"{r['ord_dt']}-{r.get('odno', '')}",
                    })
        return out


def holdings_source(env):
    """내 종목 점검(check_holdings)에 넘길 잔고 읽기. KIS 설정이 없으면 None. 부를 때마다 읽는다(토큰은 파일에 남는다)."""
    if not (env.get("ONTO_KIS_ENV") or env.get("KIS_APP_KEY")):
        return None
    return lambda: KisClient.from_env(env).holdings()


def _position_start(fills: list[dict], held_qty: Decimal) -> int | None:
    """지금 들고 있는 물량이 시작된 체결의 자리. 잔고 수량에서 거꾸로 되짚어(산 것은 빼고 판 것은 더해) 0이 되는 곳."""
    left = held_qty
    for i in range(len(fills) - 1, -1, -1):
        left += fills[i]["qty"] if fills[i]["side"] == "sell" else -fills[i]["qty"]
        if left == 0:
            return i
        if left < 0:
            return None
    return None


def sync(conn, kis, today: date) -> list[str]:
    """살아 있는 계획을 KIS 잔고 · 체결과 맞춰 '샀음' · '팔았음'을 체결마다 적는다. 한 일을 문장 목록으로 돌려준다.
    kis: holdings() -> {ticker: {"qty", "avg"}}, fills(start, end) -> [...] 를 가진 것(시험은 가짜를 넘긴다)."""
    open_plans = conn.execute(
        "SELECT p.id, p.cik, p.status, p.created, c.ticker FROM trade_plan p JOIN company c ON c.cik = p.cik "
        "WHERE p.status <> 'closed' AND c.ticker IS NOT NULL ORDER BY p.id"
    ).fetchall()
    if not open_plans:
        return []
    trades = conn.execute(
        "SELECT plan_id, happened, qty, ref FROM trade_plan_event WHERE kind IN ('buy', 'sell') AND plan_id = ANY(%s) "
        "ORDER BY happened, id",
        ([p["id"] for p in open_plans],),
    ).fetchall()
    held = kis.holdings()
    start = min([p["created"] for p in open_plans] + [e["happened"] for e in trades])
    if any(p["status"] == "waiting" and p["ticker"].upper() in held for p in open_plans):
        start = min(start, today - LOOKBACK)
    fills = kis.fills(start, today)
    done = []
    for p in open_plans:
        t = p["ticker"].upper()
        mine = [e for e in trades if e["plan_id"] == p["id"]]
        fs = [f for f in fills if f["ticker"] == t]
        have = held.get(t)
        if p["status"] == "waiting":
            if have:
                i = _position_start(fs, have["qty"])
                if i is None:  # 거슬러 간 기간 안에서 시작을 못 찾음
                    price = have["avg"].quantize(Decimal("0.01"))
                    plans.record_trade(conn, p["cik"], "buy", price, qty=have["qty"], on=today, note=f"{NOTE}(잔고 평균 매입가)")
                    done.append(f"{t} 샀음 {price} ({today}, 잔고 평균 매입가)")
                    continue
                new = fs[i:]
            else:  # 두 번 사이에 사고 다 판 경우
                new = [f for f in fs if f["date"] >= p["created"]]
                while new and new[0]["side"] == "sell":
                    new.pop(0)
        elif any(e["qty"] is None for e in mine):  # 말로 적어 수량을 모름 → 다 팔렸을 때만 한 줄
            sells = [f for f in fs if f["side"] == "sell" and f["date"] >= mine[-1]["happened"]]
            if not have and sells:
                price = plans._avg_price(sells)
                plans.record_trade(conn, p["cik"], "sell", price, on=sells[-1]["date"], note=NOTE)
                done.append(f"{t} 팔았음 {price} ({sells[-1]['date']})")
            elif not have:
                done.append(f"{t} 잔고에 없는데 매도 체결을 못 찾음 → 적지 않음(말로 적어야 함)")
            continue
        else:
            by_hand = [e["happened"] for e in mine if e["ref"] is None]  # 손으로(또는 잔고 평균으로) 적은 날까지는 이미 반영된 것
            since = max(by_hand) + timedelta(days=1) if by_hand else mine[0]["happened"]
            seen = {e["ref"] for e in mine}
            new = [f for f in fs if f["date"] >= since and f["ref"] not in seen]
        status = p["status"]
        for f in new:
            try:
                status = plans.record_trade(
                    conn, p["cik"], f["side"], f["price"], qty=f["qty"], on=f["date"], note=NOTE, ref=f["ref"]
                )
            except ValueError as e:
                done.append(f"{t} {f['date']} 체결을 적지 못함: {e}")
                break
            done.append(f"{t} {'샀음' if f['side'] == 'buy' else '팔았음'} {plans._price('체결가', f['price'])} ({f['date']})")
            if status == "closed":
                done.append(f"{t} 다 팔아 끝남")
                break
        if status == "holding" and not have:
            done.append(f"{t} 잔고에 없는데 매도 체결을 못 찾음 → 적지 않음(말로 적어야 함)")
    return done

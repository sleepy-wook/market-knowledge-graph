"""선택 부품: 한국투자증권(KIS) 잔고 · 체결 내역을 읽어 '샀다 · 팔았다'를 자동으로 적는다.

핵심(plans.py)은 KIS 없이 말로 적는 것만으로 돈다. 이 파일은 KIS 키가 있는 사람만 쓴다(`onto sync-kis`).
읽기 전용이다: 잔고(TTTS3012R) · 체결기준현재잔고(CTRP6504R, 달러 예수금) · 주문체결내역(TTTS3035R) · 일별 시세(HHDFS76240000)만
부르고 주문 API는 없다.
체결 하나가 기록 한 줄이 된다(날짜 · 체결가 · 수량 · 주문번호). 수량은 장부에만 남고 공개 화면에는 비중(%)으로 나간다.
같은 실행에서 내 종목 한 장(비중 · 쏠림 · 같이 움직이는 짝 · 손절까지, %만)을 portfolio_day에 하루 한 줄 적는다(snapshot).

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
import math
import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

import requests
from psycopg.types.json import Jsonb

from onto import plans

DOMAIN = "https://openapi.koreainvestment.com:9443"
NOTE = "KIS 자동 기록"
LOOKBACK = timedelta(days=365)  # 계획보다 먼저 산 물량의 시작을 찾으러 거슬러 가는 기간
EXCD = {"NASD": "NAS", "NYSE": "NYS", "AMEX": "AMS"}  # 잔고의 거래소 코드 → 시세 조회의 거래소 코드
MIN_DAYS = 60  # 두 종목이 함께 잰 수익률 날이 이보다 적으면 상관을 내지 않는다
TOGETHER = 0.7  # 상관이 이 이상이면 '같이 움직이는 짝'


class KisClient:
    """토큰 파일은 {"access_token", "expires_at"(ISO)} 모양. 다른 프로그램(주식 MCP)과 같은 파일을 쓰면 발급이 늘지 않는다."""

    def __init__(self, app_key: str, app_secret: str, account_no: str, token_file: Path, http=requests):
        self.key, self.secret, self.account, self.token_file, self.http = (
            app_key,
            app_secret,
            account_no,
            token_file,
            http,
        )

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

    def _get(self, path: str, tr_id: str, params: dict, cont: str = ""):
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
        return r, d

    def _pages(self, path: str, tr_id: str, params: dict, max_pages: int = 50):
        params = {"CANO": self.account[:8], "ACNT_PRDT_CD": self.account[8:], **params}
        cont = ""
        for _ in range(max_pages):
            r, d = self._get(path, tr_id, params, cont)
            yield d
            if r.headers.get("tr_cont") not in ("F", "M"):
                return
            params |= {"CTX_AREA_FK200": d.get("ctx_area_fk200", ""), "CTX_AREA_NK200": d.get("ctx_area_nk200", "")}
            cont = "N"
        raise RuntimeError("KIS 내역이 너무 많다. 기간을 줄여야 한다")

    def holdings(self) -> dict[str, dict]:
        """지금 가진 미국 종목 → {"qty": 수량, "avg": 평균 매입가, "now": 현재가(KIS가 주는 값, 없으면 0), "ex": 거래소}."""
        held = {}
        for ex in ("NASD", "NYSE", "AMEX"):  # NASD가 다른 거래소 보유분까지 주기도 한다 → 티커로 합친다
            p = {"OVRS_EXCG_CD": ex, "TR_CRCY_CD": "USD", "CTX_AREA_FK200": "", "CTX_AREA_NK200": ""}
            for page in self._pages("/uapi/overseas-stock/v1/trading/inquire-balance", "TTTS3012R", p):
                for r in page.get("output1", []):
                    qty = Decimal(r.get("ovrs_cblc_qty") or "0")
                    if qty > 0:
                        avg, now = Decimal(r.get("pchs_avg_pric") or "0"), Decimal(r.get("now_pric2") or "0")
                        where = r.get("ovrs_excg_cd") or ex
                        held[r["ovrs_pdno"].upper()] = {"qty": qty, "avg": avg, "now": now, "ex": where}
        return held

    def cash(self) -> Decimal:
        """달러 예수금. 해외주식 체결기준현재잔고(CTRP6504R)의 통화별 줄 중 USD의 외화예수금. 달러 줄이 없으면 0."""
        p = {
            "CANO": self.account[:8], "ACNT_PRDT_CD": self.account[8:], "WCRC_FRCR_DVSN_CD": "02",
            "NATN_CD": "840", "TR_MKET_CD": "00", "INQR_DVSN_CD": "00",
        }  # fmt: skip
        _, d = self._get("/uapi/overseas-stock/v1/trading/inquire-present-balance", "CTRP6504R", p)
        usd = next((r for r in d.get("output2") or [] if r.get("crcy_cd") == "USD"), None)
        return Decimal(usd.get("frcr_dncl_amt_2") or "0") if usd else Decimal(0)

    def closes(self, ticker: str, ex: str) -> list[tuple[date, Decimal]]:
        """최근 100거래일 종가(수정주가), 오래된 것부터. ex: 잔고의 거래소 코드(NASD · NYSE · AMEX). 시세 조회라 계좌를 쓰지 않는다."""
        p = {"AUTH": "", "EXCD": EXCD.get(ex, "NAS"), "SYMB": ticker, "GUBN": "0", "BYMD": "", "MODP": "1"}
        _, d = self._get("/uapi/overseas-price/v1/quotations/dailyprice", "HHDFS76240000", p)
        rows = [(r.get("xymd"), Decimal(r.get("clos") or "0")) for r in d.get("output2") or []]
        return sorted((datetime.strptime(day, "%Y%m%d").date(), c) for day, c in rows if day and c > 0)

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
                    out.append(
                        {
                            "date": datetime.strptime(r["ord_dt"], "%Y%m%d").date(),
                            "side": side,
                            "ticker": r["pdno"].upper(),
                            "qty": qty,
                            "price": Decimal(r["ft_ccld_unpr3"]),
                            "ref": f"{r['ord_dt']}-{r.get('odno', '')}",
                        }
                    )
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
                    plans.record_trade(
                        conn, p["cik"], "buy", price, qty=have["qty"], on=today, note=f"{NOTE}(잔고 평균 매입가)"
                    )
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
            by_hand = [
                e["happened"] for e in mine if e["ref"] is None
            ]  # 손으로(또는 잔고 평균으로) 적은 날까지는 이미 반영된 것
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
            done.append(
                f"{t} {'샀음' if f['side'] == 'buy' else '팔았음'} {plans._price('체결가', f['price'])} ({f['date']})"
            )
            if status == "closed":
                done.append(f"{t} 다 팔아 끝남")
                break
        if status == "holding" and not have:
            done.append(f"{t} 잔고에 없는데 매도 체결을 못 찾음 → 적지 않음(말로 적어야 함)")
    return done


def _returns(closes: list) -> dict:
    """날마다 전날 종가 대비 수익률. closes: [(날, 종가)] 오래된 것부터."""
    return {d: float(c / p - 1) for (_, p), (d, c) in pairwise(closes)}


def _corr(a: dict, b: dict) -> tuple[float, int] | None:
    """두 종목이 함께 잰 날들의 수익률 상관(피어슨)과 그 날 수. 날이 MIN_DAYS보다 적거나 한쪽이 안 움직였으면 None."""
    days = sorted(set(a) & set(b))
    if len(days) < MIN_DAYS:
        return None
    x, y = [a[d] for d in days], [b[d] for d in days]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sxy = sum((i - mx) * (j - my) for i, j in zip(x, y))
    sxx, syy = sum((i - mx) ** 2 for i in x), sum((j - my) ** 2 for j in y)
    if not sxx or not syy:
        return None
    return sxy / math.sqrt(sxx * syy), len(days)


def portfolio(held: dict, closes: dict, stops: dict, cash: Decimal | None = None) -> dict:
    """내 종목 한 장에 실을 %만 계산한다(세면 나오는 숫자. 사라 · 팔아라는 없다).
    held: {티커: {"qty", "avg", "now"}}(KIS 잔고), closes: {티커: [(날, 종가)]}, stops: {티커: 계획의 손절가},
    cash: 달러 예수금(모르면 None → 주식끼리 100%).
    값: {"holdings": [{"ticker", "weight", "day_pct", "vs_avg_pct", "to_stop_pct"}](비중 큰 순, 주식 + 현금 = 100),
         "cash_pct"(달러 현금 비중, 모르면 null), "top1", "top3"(보이는 비중 %),
         "n_eff"(실질 종목 수 = 1 ÷ Σ(주식끼리 비중)². 현금은 세지 않는다), "pairs": [{"a", "b", "corr", "days"}](상관 ≥ TOGETHER),
         "loose"(그보다 약한 짝 수), "unpriced"(현재가도 종가도 없어 비중에서 뺀 티커),
         "last_close"(마지막 종가 날, day_pct는 그날의 전 거래일 대비)}. 수량 · 금액 · 가격은 나가지 않는다."""
    from onto.queries import _pct

    price, unpriced = {}, []
    for t, h in held.items():
        last = (closes.get(t) or [(None, Decimal(0))])[-1][1]
        if h.get("now") or last:
            price[t] = h.get("now") or last
        else:
            unpriced.append(t)
    value = {t: held[t]["qty"] * p for t, p in price.items()}
    stocks = sum(value.values())
    total = stocks + (cash or 0)
    share = {t: v / total for t, v in value.items()} if total else {}  # 보이는 비중(현금 포함 전체 중)
    rows = []
    for t in sorted(share, key=lambda t: (-share[t], t)):
        c = closes.get(t) or []
        rows.append({
            "ticker": t, "weight": round(float(share[t] * 100), 2),
            "day_pct": _pct(c[-1][1], c[-2][1]) if len(c) >= 2 else None,
            "vs_avg_pct": _pct(price[t], held[t].get("avg")),
            "to_stop_pct": _pct(stops[t], price[t]) if stops.get(t) else None,
        })  # fmt: skip
    rets = {t: _returns(closes.get(t) or []) for t in share}
    pairs, loose = [], 0
    for i, a in enumerate(rows):
        for b in rows[i + 1 :]:
            got = _corr(rets[a["ticker"]], rets[b["ticker"]])
            if got is None:
                continue
            if got[0] >= TOGETHER:
                pairs.append({"a": a["ticker"], "b": b["ticker"], "corr": round(got[0], 2), "days": got[1]})
            else:
                loose += 1
    ws = sorted((float(s) for s in share.values()), reverse=True)
    among = [float(v / stocks) for v in value.values()] if stocks else []  # 주식끼리 비중
    last = max((c[-1][0] for c in closes.values() if c), default=None)  # 등락 · 상관을 잰 마지막 종가 날
    return {
        "last_close": last.isoformat() if last else None,
        "holdings": rows, "cash_pct": round(float(cash / total * 100), 2) if cash is not None and total else None,
        "top1": round(ws[0] * 100, 2) if ws else None, "top3": round(sum(ws[:3]) * 100, 2) if ws else None,
        "n_eff": round(1 / sum(w * w for w in among), 1) if among else None,
        "pairs": sorted(pairs, key=lambda p: -p["corr"]), "loose": loose, "unpriced": sorted(unpriced),
    }  # fmt: skip


def snapshot(conn, kis, today: date) -> dict:
    """잔고 · 일별 종가를 읽어 portfolio()의 %를 그날 한 줄로 portfolio_day에 적는다(같은 날 다시 돌리면 덮어쓴다).
    kis: holdings(), closes(티커, 거래소), cash()를 가진 것(시험은 가짜). 한 종목 시세를 못 읽으면 그 종목은 등락 · 상관 없이,
    달러 예수금을 못 읽으면 현금 없이(cash_pct null) 간다."""
    held = {t.upper(): h for t, h in kis.holdings().items()}
    try:
        cash = kis.cash()
    except (RuntimeError, requests.RequestException):
        cash = None
    closes = {}
    for t, h in held.items():
        try:
            closes[t] = kis.closes(t, h.get("ex") or "NASD")
        except (RuntimeError, requests.RequestException):
            closes[t] = []
    stops = {p["ticker"].upper(): p["stop"] for p in plans.list_plans(conn, "open") if p["ticker"]}
    body = portfolio(held, closes, stops, cash)
    conn.execute(
        "INSERT INTO portfolio_day (day, body) VALUES (%s, %s) "
        "ON CONFLICT (day) DO UPDATE SET body = EXCLUDED.body, made = now()",
        (today, Jsonb(body)),
    )
    return body

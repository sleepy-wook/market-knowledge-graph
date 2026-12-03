"""내 매매 계획 장부: 정하기 · 고치기, 샀다 · 팔았다 적기, 읽기.

계획(trade_plan)은 종목마다 살아 있는 한 줄, 기록(trade_plan_event)은 쌓기만 한다.
가격은 사용자가 정한 것을 받아 적을 뿐이다. 금액은 다루지 않는다.
수량은 나눠 산 · 판 것의 평균과 비중을 내려고 기록에만 두고, 공개용 읽기(private=False)에서는 비중(%)으로만 나간다.
잘못된 요청은 ValueError(사용자에게 보여 줄 한국어 문장)로 알린다.
"""

import json
from datetime import date
from decimal import Decimal, InvalidOperation

from psycopg.types.json import Jsonb

from onto.ingest import _upsert_company
from onto.sec import TICKERS_URL

PRICES = ("entry", "stop", "target")
LABEL = {"entry": "진입가", "stop": "손절가", "target": "익절가"}


def _price(name: str, v) -> Decimal:
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        raise ValueError(f"{LABEL.get(name, name)} 값이 숫자가 아니다: {v}") from None
    if not d.is_finite() or d <= 0:
        raise ValueError(f"{LABEL.get(name, name)} 값은 0보다 커야 한다: {v}")
    return Decimal(format(d.normalize(), "f"))  # 150.0 → 150 (도구는 숫자를 실수로 넘긴다)


def _check(entry: Decimal, stop: Decimal, target: Decimal, holding: bool) -> None:
    if target <= entry:
        raise ValueError(f"익절가({target})는 진입가({entry})보다 높아야 한다")
    if stop >= target:
        raise ValueError(f"손절가({stop})는 익절가({target})보다 낮아야 한다")
    if not holding and stop >= entry:  # 보유 중에는 손절을 진입가 위로 올릴 수 있다(수익 지키기)
        raise ValueError(f"손절가({stop})는 진입가({entry})보다 낮아야 한다")


def ensure_company(conn, ticker: str, fetch) -> dict:
    """그래프에 있으면 그 회사, 없으면 SEC 티커 목록에서 찾아 회사 줄만 만든다(공시는 받지 않는다)."""
    row = conn.execute("SELECT cik, ticker, name FROM company WHERE upper(ticker) = upper(%s)", (ticker,)).fetchone()
    if row:
        return row
    if fetch is None:
        raise ValueError(f"{ticker}는 아직 그래프에 없다. 서버에서 `onto add {ticker.upper()}`로 넣어야 한다")
    hit = next((c for c in json.loads(fetch(TICKERS_URL)).values() if c["ticker"].upper() == ticker.upper()), None)
    if hit is None:
        raise ValueError(f"SEC 티커 목록에 없다: {ticker}")
    _upsert_company(conn, hit["cik_str"], hit["ticker"].upper(), hit["title"])
    return {"cik": hit["cik_str"], "ticker": hit["ticker"].upper(), "name": hit["title"]}


def _open_plan(conn, cik: int) -> dict | None:
    return conn.execute("SELECT * FROM trade_plan WHERE cik = %s AND status <> 'closed' FOR UPDATE", (cik,)).fetchone()


def _event(conn, plan_id: int, on: date, kind: str, *, changes=None, price=None, note=None, qty=None, ref=None) -> None:
    conn.execute(
        "INSERT INTO trade_plan_event (plan_id, happened, kind, changes, price, note, qty, ref) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (plan_id, on, kind, Jsonb(changes) if changes is not None else None, price, note, qty, ref),
    )


def set_plan(conn, cik: int, *, entry=None, stop=None, target=None, reason=None, on: date | None = None) -> str:
    """살아 있는 계획이 없으면 새로 정하고(세 가격 모두 필요), 있으면 준 칸만 고친다. 돌려주는 값: 'set' | 'change' | 'same'"""
    on = on or date.today()
    new = {k: _price(k, v) for k, v in (("entry", entry), ("stop", stop), ("target", target)) if v is not None}
    reason = reason.strip() if reason and reason.strip() else None
    plan = _open_plan(conn, cik)
    if plan is None:
        missing = [LABEL[k] for k in PRICES if k not in new]
        if missing:
            raise ValueError(f"새 계획에는 진입가 · 손절가 · 익절가가 모두 필요하다(빠진 것: {', '.join(missing)})")
        _check(new["entry"], new["stop"], new["target"], holding=False)
        pid = conn.execute(
            "INSERT INTO trade_plan (cik, entry, stop, target, reason, created) VALUES (%s, %s, %s, %s, %s, %s) "
            "RETURNING id",
            (cik, new["entry"], new["stop"], new["target"], reason, on),
        ).fetchone()["id"]
        _event(conn, pid, on, "set", changes={k: [None, str(new[k])] for k in PRICES}, note=reason)
        return "set"

    holding = plan["status"] == "holding"
    if holding and "entry" in new and new["entry"] != plan["entry"]:
        raise ValueError("이미 산 뒤라 진입가는 못 고친다(손절가 · 익절가는 고칠 수 있다)")
    changes = {k: [str(plan[k]), str(v)] for k, v in new.items() if v != plan[k]}
    if not changes:
        return "same"
    merged = {k: new.get(k, plan[k]) for k in PRICES}
    _check(merged["entry"], merged["stop"], merged["target"], holding)
    conn.execute(
        "UPDATE trade_plan SET entry = %s, stop = %s, target = %s WHERE id = %s",
        (merged["entry"], merged["stop"], merged["target"], plan["id"]),
    )
    _event(conn, plan["id"], on, "change", changes=changes, note=reason)
    return "change"


def record_trade(conn, cik: int, side: str, price, *, qty=None, on: date | None = None, note=None, ref=None) -> str:
    """샀다 · 팔았다를 체결마다 한 줄씩 적는다. 돌려주는 값: 적은 뒤의 상태('holding' | 'closed').
    - buy: 기다림 → 보유. 보유 중에 또 사면 추가 매수
    - sell: 수량을 알고 아직 남으면 보유 그대로(일부 팔았음), 다 팔았거나 수량을 모르면 끝남
    - ref(증권사 주문번호)가 이미 적혀 있으면 아무것도 하지 않는다(자동 기록을 다시 돌려도 안 늘게)"""
    on = on or date.today()
    if side not in ("buy", "sell"):
        raise ValueError("side는 'buy' 또는 'sell'")
    p = _price("체결가", price)
    q = _price("수량", qty) if qty is not None else None
    plan = _open_plan(conn, cik)
    if plan is None:
        raise ValueError("살아 있는 계획이 없다. 먼저 계획(진입 · 손절 · 익절)을 정해야 한다")
    if ref and conn.execute(
        "SELECT 1 FROM trade_plan_event WHERE plan_id = %s AND ref = %s", (plan["id"], ref)
    ).fetchone():
        return plan["status"]
    status = "holding"
    if side == "sell":
        if plan["status"] != "holding":
            raise ValueError("아직 샀다는 기록이 없다. 먼저 buy를 적어야 한다")
        past = conn.execute(
            "SELECT kind, qty FROM trade_plan_event WHERE plan_id = %s AND kind IN ('buy', 'sell')", (plan["id"],)
        ).fetchall()
        if q is not None and all(e["qty"] is not None for e in past):
            left = sum(e["qty"] if e["kind"] == "buy" else -e["qty"] for e in past) - q
            if left < 0:
                raise ValueError(f"가진 수량보다 많이 팔 수 없다(넘치는 수량 {-left})")
            status = "holding" if left > 0 else "closed"
        else:
            status = "closed"  # 수량을 모르면 '다 팔았다'로 본다
    if status == "closed":
        conn.execute("UPDATE trade_plan SET status = 'closed', closed = %s WHERE id = %s", (on, plan["id"]))
    else:
        conn.execute("UPDATE trade_plan SET status = 'holding' WHERE id = %s", (plan["id"],))
    _event(conn, plan["id"], on, side, price=p, note=note.strip() if note and note.strip() else None, qty=q, ref=ref)
    return status


def _avg_price(events: list[dict]) -> Decimal | None:
    """수량으로 무게를 준 평균 단가(수량을 모르는 줄이 있으면 그냥 평균). 센트까지."""
    if not events:
        return None
    if all(e["qty"] is not None for e in events):
        v = sum(e["qty"] * e["price"] for e in events) / sum(e["qty"] for e in events)
    else:
        v = sum(e["price"] for e in events) / len(events)
    return Decimal(format(v.quantize(Decimal("0.01")).normalize(), "f"))


def list_plans(conn, status: str = "open", private: bool = False) -> list[dict]:
    """status: 'open'(기다림 + 보유) | 'closed' | 'all'. 살아 있는 것 먼저, 그 안에서는 최근 것 먼저.
    행: {"ticker", "name", "entry", "stop", "target", "reason", "status", "created", "closed",
         "bought"(평균 산 가격), "sold"(평균 판 가격), "remaining_pct", "return_pct", "exit",
         "events": [{"happened", "kind", "changes", "price", "note", "weight"}]}
    weight: 그 체결이 산 수량 전체에서 차지하는 비중(%). remaining_pct: 아직 들고 있는 비중(%). 수량을 모르면 null.
    private=True(로그인한 도구)일 때만 events에 "qty", 행에 "shares"(남은 수량)가 붙는다. 공개 화면에는 수량이 나가지 않는다."""
    if status not in ("open", "closed", "all"):
        raise ValueError("status는 'open' · 'closed' · 'all' 중 하나")
    where = {"open": "p.status <> 'closed'", "closed": "p.status = 'closed'", "all": "true"}[status]
    plans = conn.execute(
        f"SELECT p.*, c.ticker, c.name FROM trade_plan p JOIN company c ON c.cik = p.cik WHERE {where} "
        "ORDER BY (p.status = 'closed'), coalesce(p.closed, p.created) DESC, p.id DESC"
    ).fetchall()
    events = conn.execute(
        "SELECT plan_id, happened, kind, changes, price, note, qty FROM trade_plan_event "
        "WHERE plan_id = ANY(%s) ORDER BY happened, id",
        ([p["id"] for p in plans],),
    ).fetchall()
    out = []
    for p in plans:
        mine = [e for e in events if e["plan_id"] == p["id"]]
        buys = [e for e in mine if e["kind"] == "buy"]
        sells = [e for e in mine if e["kind"] == "sell"]
        bought, sold = _avg_price(buys), _avg_price(sells)
        total = sum(e["qty"] for e in buys) if buys and all(e["qty"] is not None for e in buys) else None
        left = total - sum(e["qty"] for e in sells) if total and all(e["qty"] is not None for e in sells) else None
        shown = []
        for e in mine:
            ev = {k: e[k] for k in ("happened", "kind", "changes", "price", "note")}
            ev["weight"] = round(e["qty"] / total * 100) if total and e["qty"] is not None else None
            if private:
                ev["qty"] = e["qty"]
            shown.append(ev)
        row = {k: p[k] for k in ("ticker", "name", "entry", "stop", "target", "reason", "status", "created", "closed")}
        row |= {"bought": bought, "sold": sold, "remaining_pct": None, "return_pct": None, "exit": None, "events": shown}
        if p["status"] == "holding" and left is not None:
            row["remaining_pct"] = round(left / total * 100)
        if private:
            row["shares"] = left if p["status"] == "holding" else None
        if p["status"] == "closed" and bought and sold:
            row["return_pct"] = str(((sold / bought - 1) * 100).quantize(Decimal("0.1")))
            row["exit"] = "target" if sold >= p["target"] else "stop" if sold <= p["stop"] else "manual"
        out.append(row)
    return out

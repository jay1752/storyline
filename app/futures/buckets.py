"""Which group a stock is in on the Futures tab. Nothing is tracked by hand any more: the list is every F&O stock, and the groups are worked out.

- Open: the user logged buy fills that are not yet sold (the fill log).
- Buy plans: a /fno-4agent run exists, its latest rating is Buy or Overweight, the plan is not blocked by a gate, and today's money-flow score is at least
  BUY_MIN_SCORE. The score is recomputed from the stored sessions every time, so a stock whose flow weakens drops to Potential after the next pull and returns
  when the flow recovers (the user, 2026-11-24: Buy plans held stocks with negative flow on a stale rating).
- Potential: analysed by /fno-4agent but not (now) a buy: Hold, Underweight or Sell ratings, a buy that a gate blocks, or a buy whose flow score is under the limit.
- Watching: not in any group above, but delivered shares were very high on up days over the last WINDOW sessions (see `heavy_delivery`).
"Tracked" is the whole F&O list. A stock that is in none of the groups is just in that list.
"""
from __future__ import annotations

import statistics

from . import derive

# "Very high delivery in the last 10 sessions" (the user, 2026-11-24): delivered shares averaged at least this many times the average of the
# BASELINE sessions before, at least this share of the window's delivered rupees came on up days, and at least this many of the sessions were up days.
DELIV_X_MIN = 1.5
UP_SHARE_MIN = 65.0
UP_DAYS_MIN = 6


def heavy_delivery(conn, fno: list[str] | None = None) -> dict[str, dict]:
    """{symbol: {dlv_x, up_share, up_days, net_cr}} for F&O stocks that meet the three limits above. One pass over cash_day for every stock."""
    sess = derive.sessions(conn)
    k = derive.WINDOW
    if len(sess) < k + 10:
        return {}
    win, base = sess[-k:], sess[-(k + derive.BASELINE):-k]
    want = set(fno if fno is not None else derive.fno_symbols(conn))
    q = ",".join("?" * (len(win) + len(base)))
    rows: dict[str, dict[str, tuple]] = {}
    for r in conn.execute(f"SELECT symbol, date, prev_close, close, vwap, delivered FROM cash_day WHERE date IN ({q})", [*win, *base]):
        if r["symbol"] in want and r["delivered"] is not None:
            rows.setdefault(r["symbol"], {})[r["date"]] = (r["prev_close"], r["close"], r["vwap"], r["delivered"])
    out = {}
    for s, d in rows.items():
        if len(d) < len(win) + len(base) // 2 or not all(x in d for x in win):
            continue
        b = [d[x][3] for x in base if x in d]
        if len(b) < 10 or not statistics.mean(b):
            continue
        dlv_x = statistics.mean(d[x][3] for x in win) / statistics.mean(b)
        up = dn = 0.0
        up_days = 0
        for x in win:
            pc, c, vw, dq = d[x]
            val = dq * (vw or c or 0) / 1e7
            if pc and c and c > pc:
                up += val
                up_days += 1
            elif pc and c and c < pc:
                dn += val
        share = up / (up + dn) * 100 if up + dn else 0.0
        if dlv_x >= DELIV_X_MIN and share >= UP_SHARE_MIN and up_days >= UP_DAYS_MIN:
            out[s] = dict(dlv_x=dlv_x, up_share=share, up_days=up_days, net_cr=up - dn)
    return out


def _open_symbols(conn) -> set[str]:
    lots: dict[str, int] = {}
    for r in conn.execute("SELECT symbol, kind, lots FROM fill WHERE kind IN ('buy','sell') AND lots ORDER BY date, id"):
        s = r["symbol"]
        lots[s] = lots.get(s, 0) + (r["lots"] if r["kind"] == "buy" else -min(r["lots"], lots.get(s, 0)))
    return {s for s, n in lots.items() if n > 0}


BUY_RATINGS = ("Buy", "Overweight")
BUY_MIN_SCORE = 2
GROUPS_FILE = "/Users/jaydeepsarraf/fno-agents/data/plan_groups.json"      # the groups as of the last pull, for the price watch (a separate process)


def flow_score(conn, symbol: str) -> int | None:
    D = derive.stock_series(conn, symbol, light=True)
    return derive.summary(D, conn, symbol).get("score") if D else None


def analysed(conn) -> dict[str, dict]:
    """{symbol: {rating, status}} for every stock a /fno-4agent run (or a saved plan) exists for; the rating is the latest run's."""
    out: dict[str, dict] = {}
    for r in conn.execute("SELECT symbol, rating, MAX(started_at) FROM agent_run WHERE source = 'fno-4agent' GROUP BY symbol"):
        out[r["symbol"]] = dict(rating=r["rating"], status=None)
    for r in conn.execute("SELECT symbol, status FROM plan WHERE status IS NOT NULL AND status != 'none'"):
        out.setdefault(r["symbol"], dict(rating=None, status=None))["status"] = r["status"]
    return out


def classify(conn, fno: list[str] | None = None) -> dict[str, str]:
    """{symbol: 'open' | 'buy' | 'potential' | 'watching'}; a stock without a group is absent."""
    out: dict[str, str] = {}
    for s in heavy_delivery(conn, fno):
        out[s] = "watching"
    for s, a in analysed(conn).items():
        wants_buy = a["rating"] in BUY_RATINGS and a["status"] != "blocked"
        if wants_buy:
            sc = flow_score(conn, s)
            wants_buy = sc is not None and sc >= BUY_MIN_SCORE
        out[s] = "buy" if wants_buy else "potential"
    for s in _open_symbols(conn):
        out[s] = "open"
    return out


def write_groups(conn) -> None:
    """Save today's groups and flow scores for the price watch, which runs outside the app. Written after each pull; a failure here never costs the pull."""
    import json
    from datetime import datetime, timezone
    groups = classify(conn)
    out = {s: dict(bucket=b, score=flow_score(conn, s)) for s, b in groups.items()}
    with open(GROUPS_FILE, "w") as f:
        json.dump(dict(at=datetime.now(timezone.utc).isoformat(timespec="seconds"), session=derive.last_session(conn), groups=out), f)

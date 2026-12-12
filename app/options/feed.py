"""The Options lab's own live pull: NSE's public option-chain pages, read straight from this Mac. No broker login and no Claude connector.

    pull(symbol, expiries)      save the chains of those expiries, the spot and the expiry list into opt_live.json
    refresh(p)                  what the screen's Refresh button does: India VIX, the expiry the rule would trade (and the next one for a
                                calendar), and the expiries of this underlying's open trades
    start()                     a background loop: every EVERY_MIN minutes in market hours it refreshes India VIX and every open trade's chain,
                                then posts a macOS notification the first time a trade's call turns to EXIT or one of its entry rules breaks

NSE answers these addresses only to a browser-like session that has opened the site first, and may refuse for a while if asked too often, so
calls are spaced a second apart and a failure leaves the previous snapshot in place. Prices are NSE's delayed feed with one level of bid and
ask, stamped with NSE's own time. Nothing here places an order.

    api/option-chain-contract-info?symbol=X                           the expiry dates
    api/option-chain-v3?type=Indices|Equity&symbol=X&expiry=DD-Mon-YYYY   one expiry's chain
    api/allIndices                                                    India VIX
"""
import subprocess
import threading
import time
from datetime import datetime

import requests

from app.options import broker, data, engine, live
from app.options.engine import Params

SITE = "https://www.nseindia.com"
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
      "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9", "Referer": SITE + "/option-chain"}
EVERY_MIN = 5
_lock = threading.Lock()
_state = dict(session=None, opened=0.0, last=None, error=None)


class FeedError(RuntimeError):
    pass


def _session() -> requests.Session:
    if _state["session"] is None or time.time() - _state["opened"] > 600:
        s = requests.Session()
        s.headers.update(UA)
        s.get(SITE + "/option-chain", timeout=20)                 # the cookies the API insists on
        _state.update(session=s, opened=time.time())
    return _state["session"]


def _get(path: str, params: dict | None = None):
    for attempt in (1, 2):
        try:
            r = _session().get(f"{SITE}/api/{path}", params=params, timeout=30)
            if r.status_code == 200:
                j = r.json()
                if j:
                    return j
        except (requests.RequestException, ValueError):
            pass
        _state["session"] = None                                  # a refused or empty answer: open the site again and try once more
        time.sleep(2)
    raise FeedError(f"NSE did not answer {path}")


def _iso(d: str) -> str:
    return datetime.strptime(d, "%d-%b-%Y").strftime("%Y-%m-%d")


def _side(q: dict | None, lot: float):
    if not q or not q.get("lastPrice") and not q.get("buyPrice1") and not q.get("sellPrice1"):
        return None
    return [q.get("lastPrice") or 0, q.get("buyPrice1") or 0, q.get("sellPrice1") or 0, (q.get("openInterest") or 0) * lot]


def vix() -> float:
    j = _get("allIndices")
    row = next((x for x in j.get("data", []) if x.get("index") == "INDIA VIX"), None)
    if not row:
        raise FeedError("India VIX is not in NSE's index list")
    at = datetime.strptime(j["timestamp"], "%d-%b-%Y %H:%M").strftime("%Y-%m-%d %H:%M:%S") if j.get("timestamp") else live.now_ist().strftime("%Y-%m-%d %H:%M:%S")
    snap = data.read_json(data.LIVE, {})
    snap["VIX"] = {"value": float(row["last"]), "at": at, "src": "NSE"}
    data.write_json(data.LIVE, snap)
    return float(row["last"])


def expiries(symbol: str) -> list[str]:
    return sorted(_iso(e) for e in _get("option-chain-contract-info", {"symbol": symbol}).get("expiryDates", []))


def pull(symbol: str, want: list[str], listed: list[str] | None = None) -> list[str]:
    """Save these expiries' chains (ISO dates) from NSE; if NSE refuses, from 5paisa (last prices only). Returns the ones saved."""
    try:
        return _pull_nse(symbol, want, listed)
    except FeedError:
        if not broker.available():
            raise
    try:
        listed = broker.expiries(symbol)
        _, lot = data.chains(symbol)
        got = {e: broker.chain(symbol, e, int(lot) if lot and float(lot).is_integer() else (lot or 1)) for e in want if e in listed}
    except broker.BrokerError as e:
        raise FeedError(f"NSE did not answer and {e}") from e
    today = live.now_ist().strftime("%Y-%m-%d")
    snap = data.read_json(data.LIVE, {})
    s = snap.setdefault(symbol, {})
    s["chains"] = {e: c for e, c in s.get("chains", {}).items() if e >= today}
    s["chains"].update(got)
    s["expiry_list"] = listed
    data.write_json(data.LIVE, snap)
    return sorted(got)


def _pull_nse(symbol: str, want: list[str], listed: list[str] | None = None) -> list[str]:
    listed = listed or expiries(symbol)
    _, lot = data.chains(symbol)
    lot = int(lot) if lot and float(lot).is_integer() else (lot or 1)
    kind = "Indices" if symbol in data.INDICES else "Equity"
    today = live.now_ist().strftime("%Y-%m-%d")
    got, spot, stamp = {}, None, None
    for e in want:
        if e not in listed:
            continue
        time.sleep(1)
        rec = _get("option-chain-v3", {"type": kind, "symbol": symbol, "expiry": datetime.strptime(e, "%Y-%m-%d").strftime("%d-%b-%Y")}).get("records") or {}
        rows = [dict(k=r["strikePrice"], c=_side(r.get("CE"), lot), p=_side(r.get("PE"), lot)) for r in rec.get("data", []) if r.get("strikePrice")]
        rows = sorted((r for r in rows if r["c"] or r["p"]), key=lambda r: r["k"])
        if not rows:
            continue
        stamp = datetime.strptime(rec["timestamp"], "%d-%b-%Y %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S") if rec.get("timestamp") else None
        spot = rec.get("underlyingValue") or spot
        got[e] = {"at": stamp or live.now_ist().strftime("%Y-%m-%d %H:%M:%S"), "lot": lot, "rows": rows, "src": "NSE"}
    snap = data.read_json(data.LIVE, {})
    s = snap.setdefault(symbol, {})
    s["chains"] = {e: c for e, c in s.get("chains", {}).items() if e >= today}       # expired chains go
    s["chains"].update(got)
    s["expiry_list"] = listed
    if spot:
        s["spot"], s["spot_at"] = spot, (stamp or "").replace(" ", "T")
    data.write_json(data.LIVE, snap)
    return sorted(got)


def _rule_expiries(p: Params, listed: list[str]) -> list[str]:
    """The expiry live.check_entry would use for this rule, and the one after it for a calendar."""
    import pandas as pd
    today = pd.Timestamp(live.now_ist().date())
    exps = sorted(pd.Timestamp(e) for e in listed)
    if p.expiry_kind == "monthly":
        exps = sorted(engine.monthly_only(exps))
    window = [e for e in exps if p.exit_dte < (e - today).days <= p.entry_dte and (e - today).days > 0]
    if not window:
        return []
    e = max(window)
    out = [e]
    if any(x[1] == "far" for x in engine.legs_of(p)):
        out += [x for x in exps if x > e][:1]
    return [x.strftime("%Y-%m-%d") for x in out]


def _trade_expiries(symbol: str) -> list[str]:
    out = []
    for tr in live.trades():
        if tr["symbol"] == symbol:
            out += [tr["expiry"]] + ([tr["far_expiry"]] if tr.get("far_expiry") else [])
    return out


def _listed(symbol: str) -> list[str]:
    try:
        return expiries(symbol)
    except FeedError:
        if not broker.available():
            raise
        try:
            return broker.expiries(symbol)
        except broker.BrokerError as e:
            raise FeedError(f"NSE did not answer and {e}") from e


def _watch_params(symbol: str | None = None) -> list[Params]:
    out = []
    for w in live.watchlist():
        if symbol is None or w["params"].get("symbol") == symbol:
            out.append(Params(**{k: v for k, v in w["params"].items() if k in Params.__dataclass_fields__}).clean())
    return out


def refresh(p: Params) -> dict:
    """India VIX and the chains this rule, this underlying's watched rules and its open trades need. Returns dict(saved, error)."""
    with _lock:
        try:
            try:
                vix()
            except FeedError:
                pass                                              # the chains matter more; the stored VIX stays
            time.sleep(1)
            listed = _listed(p.symbol)
            want = set(_rule_expiries(p, listed) + _trade_expiries(p.symbol))
            for wp in _watch_params(p.symbol):
                want |= set(_rule_expiries(wp, listed))
            saved = pull(p.symbol, sorted(want), listed)
            _state.update(last=live.now_ist(), error=None)
            return dict(saved=saved, error=None)
        except (FeedError, KeyError, ValueError, FileNotFoundError) as e:
            _state.update(error=str(e))
            return dict(saved=[], error=f"The live pull failed: {e}. The last saved prices are still shown.")


def refresh_all() -> dict:
    """What the loop pulls, on demand: India VIX and the chains of every stored rule and open trade. Sends no notification."""
    _tick(notify_too=False)
    err = _state.get("error")
    return dict(saved=[], error=f"The live pull failed: {err}. The last saved prices are still shown." if err else None)


def market_open(now=None) -> bool:
    now = now or live.now_ist()
    return now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) <= (15, 35)


def _tick(notify_too: bool = True) -> None:
    watched = _watch_params()
    syms = sorted({tr["symbol"] for tr in live.trades()} | {p.symbol for p in watched})
    with _lock:
        try:
            try:
                vix()
            except FeedError:
                pass
            for s in syms:
                time.sleep(1)
                listed = _listed(s)
                want = set(_trade_expiries(s))
                for p in watched:
                    if p.symbol == s:
                        want |= set(_rule_expiries(p, listed))
                pull(s, sorted(want), listed)
            _state.update(last=live.now_ist(), error=None)
        except Exception as e:  # the loop must outlive any bad answer
            _state.update(error=f"{type(e).__name__}: {e}")
    if notify_too:
        try:
            alerts()
        except Exception as e:
            _state.update(error=f"alerts: {type(e).__name__}: {e}")


def notify(title: str, msg: str) -> None:
    safe = msg.replace("\\", " ").replace('"', "'")
    try:
        subprocess.run(["osascript", "-e", f'display notification "{safe}" with title "{title}" sound name "Glass"'], check=False, timeout=20)
    except (OSError, subprocess.SubprocessError):
        pass


def alerts(send=notify) -> list[str]:
    """Notify once per trade and event: its call turning to EXIT on fresh prices, and an entry rule no longer passing. Returns what was sent."""
    sent, seen = [], {}
    for row in live.check_trades():
        tr = row["tr"]
        events = []
        if row["verdict"] == "EXIT" and not row.get("stale"):
            events.append(("EXIT", f"EXIT {tr['symbol']} {row['name']} ({row['expiry']:%d %b}): {row['reason']}"))
        if row["since"]["broken"]:
            what = "; ".join(f"{x['name']} is now {x['now']} ({x['now_text']})" for x in row["since"]["changes"] if x["broken"])
            events.append(("RULE", f"{tr['symbol']} {row['name']} ({row['expiry']:%d %b}): entry rule no longer passes. {what}. A warning, not an exit rule."))
        done = set(tr.get("alerted", []))
        for key, msg in events:
            if key not in done:
                send("Options lab", msg)
                sent.append(msg)
                done.add(key)
        seen[tr["id"]] = sorted(done)
    if sent:
        t = live.trades()
        for x in t:
            if x["id"] in seen:
                x["alerted"] = seen[x["id"]]
        data.write_json(data.TRADES, t)
    # watched rules: once per rule and expiry, when the call is ENTER
    told = {}
    for row in live.watch():
        chk, w = row["chk"], row["w"]
        if chk["verdict"] != "ENTER":
            continue
        key = chk["expiry"].strftime("%Y-%m-%d")
        if w.get("alerted", {}).get(key):
            continue
        rec = row.get("rec") or {}
        money = lambda x: "not capped" if x is None else f"Rs {x:,.0f}"
        msg = (f"ENTER {row['p'].symbol} {row['name']} ({chk['expiry']:%d %b}): {'credit' if chk['credit'] else 'debit'} {money(chk['premium_rs'])}, "
               f"max loss {money(chk['max_loss_rs'])}, max profit {money(chk['max_gain_rs'])}."
               + (f" Past: {rec['n']} trades, {rec['win']:.0f}% won, worst {money(rec['worst_rs'])}." if rec.get("n") else ""))
        send("Options lab", msg)
        sent.append(msg)
        told[w["id"]] = key
    if told:
        wl = live.watchlist()
        for x in wl:
            if x["id"] in told:
                x.setdefault("alerted", {})[told[x["id"]]] = live.now_ist().strftime("%Y-%m-%d %H:%M")
        data.write_json(data.WATCH, wl)
    return sent


def _loop() -> None:
    while True:
        if market_open():
            _tick()
        time.sleep(EVERY_MIN * 60)


def start() -> None:
    if not _state.get("thread"):
        t = threading.Thread(target=_loop, name="options-feed", daemon=True)
        _state["thread"] = t
        t.start()


def status() -> dict:
    return dict(last=_state["last"], error=_state["error"], running=bool(_state.get("thread")), every=EVERY_MIN, open=market_open(),
                broker=broker.available(), eod=eod_status())


# ------------------------------------------------------------------------------------------------------------ the end-of-day update, from the page
FNO = data.ROOT.parent                    # ~/fno-agents, where the Makefile and its logs live


def eod_start() -> bool:
    """Start the nightly job now (make options-nightly: the day's NSE files, the option history, then the saved back-tests). False if running."""
    pr = _state.get("eod")
    if pr is not None and pr.poll() is None:
        return False
    log = open(FNO / "logs" / "options_nightly.log", "a")
    _state["eod"] = subprocess.Popen(["/usr/bin/make", "-C", str(FNO), "options-nightly"], stdout=log, stderr=log, start_new_session=True)
    _state["eod_at"] = live.now_ist()
    return True


def eod_status() -> dict:
    pr = _state.get("eod")
    last = data.last_session()
    return dict(running=pr is not None and pr.poll() is None, started=_state.get("eod_at"), failed=pr is not None and pr.poll() not in (None, 0),
                last_session=last)

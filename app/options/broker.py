"""Read-only access to the user's 5paisa account through the 5paisa connector already installed on this Mac (~/Documents/5paisa-mcp).

The connector keeps its own login details and signs in by itself; this module only runs its read-only helper scripts and reads what they
print. It never runs the order scripts (place, modify, cancel) and has no way to: ALLOWED is the whole list. Nothing here places an order.

    login()                      sign the connector in (a session lasts the day)
    positions()                  the account's open option positions, parsed: symbol, expiry, side, strike, net quantity, average price, last price
    chain(symbol, expiry)        one expiry's option chain: last traded prices only (5paisa's chain has no bid or ask), in opt_live.json's row format
    expiries(symbol)             ISO expiry dates
"""
import ast
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = Path(os.environ.get("FIVEPAISA_MCP", str(Path.home() / "Documents" / "5paisa-mcp"))) / "dist" / "tools" / "exec_codes"
ALLOWED = {"login": "set_access_token.py", "expiries": "get_expiries.py", "chain": "get_optionchain.py", "positions": "fetch_positions.py"}
IST = timezone(timedelta(hours=5, minutes=30))
NAME = re.compile(r"^(\S+) (\d{2} [A-Z]{3} \d{4}) (CE|PE) ([\d.]+)$")
_state = dict(login=0.0, error=None)


class BrokerError(RuntimeError):
    pass


def _python() -> str:
    """The Python that has the 5paisa library (the connector's scripts need it): FIVEPAISA_PYTHON, or the first of the usual ones that imports it."""
    if _state.get("python"):
        return _state["python"]
    tries = [os.environ.get("FIVEPAISA_PYTHON"), "/opt/homebrew/opt/python@3.13/bin/python3.13", "/opt/homebrew/bin/python3", "/usr/local/bin/python3", "python3"]
    for c in [t for t in tries if t]:
        try:
            if subprocess.run([c, "-c", "import py5paisa, pyotp"], capture_output=True, timeout=30).returncode == 0:
                _state["python"] = c
                return c
        except (OSError, subprocess.SubprocessError):
            continue
    raise BrokerError("no Python with the 5paisa library (py5paisa) was found")


def available() -> bool:
    return all((HOME / f).exists() for f in ALLOWED.values())


def _run(what: str, *args: str, timeout: int = 60) -> str:
    if what not in ALLOWED:
        raise BrokerError(f"{what} is not a read-only call")
    if not available():
        raise BrokerError("the 5paisa connector is not installed at ~/Documents/5paisa-mcp")
    if any(not re.fullmatch(r"[A-Za-z0-9&_\-.]+", a) for a in args):
        raise BrokerError("bad argument")
    try:
        r = subprocess.run([_python(), ALLOWED[what], *args], cwd=HOME, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        raise BrokerError(f"5paisa {what} did not run: {type(e).__name__}") from e
    if r.returncode != 0:
        raise BrokerError(f"5paisa {what} failed")           # the script's own output may hold account details: not passed on
    return r.stdout


def login(force: bool = False) -> None:
    if force or time.time() - _state["login"] > 6 * 3600:
        _run("login", timeout=90)
        _state.update(login=time.time(), error=None)


def _call(what: str, *args: str) -> str:
    """Run a read-only call, signing in first, and once more after a fresh sign-in if it fails (an expired session)."""
    login()
    try:
        return _run(what, *args)
    except BrokerError:
        login(force=True)
        return _run(what, *args)


def _literal(out: str):
    i = min([x for x in (out.find("{"), out.find("[")) if x >= 0], default=-1)
    if i < 0:
        raise BrokerError("5paisa returned nothing readable")
    body = out[i:].strip()
    try:
        return json.loads(body)
    except ValueError:
        try:
            return ast.literal_eval(body)
        except (ValueError, SyntaxError) as e:
            raise BrokerError("5paisa returned nothing readable") from e


def _ms(s: str) -> int:
    return int(re.search(r"\((\d+)", s).group(1))


def _expiry_ms(symbol: str) -> dict:
    """{ISO date: the millisecond stamp 5paisa wants back}."""
    out = {}
    for e in _literal(_call("expiries", "N", symbol)).get("Expiry", []):
        ms = _ms(e["ExpiryDate"])
        out[datetime.fromtimestamp(ms / 1000, IST).strftime("%Y-%m-%d")] = ms
    return out


def expiries(symbol: str) -> list[str]:
    return sorted(_expiry_ms(symbol))


def chain(symbol: str, expiry: str, lot: float = 1) -> dict:
    ms = _expiry_ms(symbol).get(expiry)
    if ms is None:
        raise BrokerError(f"5paisa lists no {expiry} expiry for {symbol}")
    d = _literal(_call("chain", "N", symbol, str(ms)))
    by = {}
    for o in d.get("Options", []):
        if o.get("LastRate"):
            by.setdefault(float(o["StrikeRate"]), {})["c" if o["CPType"] == "CE" else "p"] = [o["LastRate"], 0, 0, o.get("OpenInterest") or 0]
    rows = [dict(k=k, c=v.get("c"), p=v.get("p")) for k, v in sorted(by.items())]
    if not rows:
        raise BrokerError(f"5paisa returned an empty chain for {symbol} {expiry}")
    at = datetime.fromtimestamp(_ms(d["TimeStamp"]) / 1000, IST).strftime("%Y-%m-%d %H:%M:%S") if d.get("TimeStamp") else datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    return {"at": at, "lot": lot, "rows": rows, "src": "5paisa (last prices, no bid or ask)"}


def parse_position(x: dict) -> dict | None:
    """One 5paisa position row as an option leg, or None for a future, a cash position or a closed one."""
    m = NAME.match(str(x.get("ScripName", "")).strip())
    qty = x.get("NetQty") or 0
    if not m or not qty:
        return None
    lot = x.get("LotSize") or 1
    avg = x.get("BuyAvgRate") if qty > 0 else x.get("SellAvgRate")
    return dict(symbol=m.group(1), expiry=datetime.strptime(m.group(2).title(), "%d %b %Y").strftime("%Y-%m-%d"), side="C" if m.group(3) == "CE" else "P",
                strike=float(m.group(4)), qty=int(qty), lot=float(lot), lots=qty / lot, avg=float(avg or x.get("AvgRate") or 0), ltp=float(x.get("LTP") or 0),
                mtm=float(x.get("MTOM") or 0))


def positions() -> list[dict]:
    rows = _literal(_call("positions"))
    return [p for p in (parse_position(x) for x in (rows if isinstance(rows, list) else [])) if p]

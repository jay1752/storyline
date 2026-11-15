"""Downloading NSE's end-of-day files for the futures tracker and reading them into plain rows.

The files (all free, no key):
    BhavCopy_NSE_FO_0_0_0_<YYYYMMDD>_F_0000.csv.zip   F&O bhavcopy (UDiFF): every future and option, one row per contract. Out about 7 pm IST.
    sec_bhavdata_full_<DDMMYYYY>.csv                   cash bhavcopy: price, volume and delivered quantity for every listed stock
    ind_close_all_<DDMMYYYY>.csv                       closes of every NSE index, India VIX included
    fao_participant_oi_<DDMMYYYY>.csv                  open interest by participant (FII, DII, Pro, Client)
    combineoi_<DDMMYYYY>.zip                           position limit (MWPL) use per stock
    fo_secban_<DDMMYYYY>.csv                           the F&O ban list for that trading day, published the evening before

Parsers take a path and return rows; they never touch the network or the database. The Client class is the only thing that talks to NSE: it
keeps NSE's cookie handshake, pauses between requests, and turns every failure into "missing" or None instead of an exception, so one bad file
never stops a pull.
"""
import csv
import io
import json
import logging
import re
import time
import zipfile
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

SITE = "https://www.nseindia.com"
ARCHIVES = "https://nsearchives.nseindia.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")
PAUSE = 0.35          # seconds between requests, the same courtesy the other NSE sources in this app use


# ------------------------------------------------------------------------------------------------------------------------ file names
def f_fo(d: date) -> str:
    return f"BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"


def f_cash(d: date) -> str:
    return f"sec_bhavdata_full_{d:%d%m%Y}.csv"


def f_index(d: date) -> str:
    return f"ind_close_all_{d:%d%m%Y}.csv"


def f_participants(d: date) -> str:
    return f"fao_participant_oi_{d:%d%m%Y}.csv"


def f_mwpl(d: date) -> str:
    return f"combineoi_{d:%d%m%Y}.zip"


def f_ban(d: date) -> str:
    return f"fo_secban_{d:%d%m%Y}.csv"


URLS = {
    f_fo: lambda d: f"{ARCHIVES}/content/fo/{f_fo(d)}",
    f_cash: lambda d: f"{ARCHIVES}/products/content/{f_cash(d)}",
    f_index: lambda d: f"{ARCHIVES}/content/indices/{f_index(d)}",
    f_participants: lambda d: f"{ARCHIVES}/content/nsccl/{f_participants(d)}",
    f_mwpl: lambda d: f"{ARCHIVES}/archives/nsccl/mwpl/{f_mwpl(d)}",
    f_ban: lambda d: f"{ARCHIVES}/archives/fo/sec_ban/{f_ban(d)}",
}


# ------------------------------------------------------------------------------------------------------------------------ the client
class Client:
    """One polite session against NSE. file() fetches an archive file once and keeps it; api() reads a JSON endpoint behind NSE's cookies."""

    def __init__(self, raw: Path):
        self.raw = Path(raw)
        self.raw.mkdir(parents=True, exist_ok=True)
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9"})
        self._warm: set[str] = set()

    def _pause(self) -> None:
        time.sleep(PAUSE)

    def file(self, fname_fn, d: date, force: bool = False) -> str:
        """Fetch one archive file for day d into the raw folder. 'have' (already stored), 'got', or 'missing' (not published, a holiday, or a failure)."""
        name = fname_fn(d)
        path = self.raw / name
        if not force and path.exists() and path.stat().st_size > 0:
            return "have"
        try:
            r = self.s.get(URLS[fname_fn](d), timeout=60)
        except requests.RequestException as e:
            logger.info("nse: %s failed: %s", name, e)
            return "missing"
        finally:
            self._pause()
        if r.status_code == 200 and r.content and not r.content.lstrip().startswith(b"<"):   # a 200 that is an HTML error page is not a file
            path.write_bytes(r.content)
            return "got"
        return "missing"

    def have(self, fname_fn, d: date) -> bool:
        p = self.raw / fname_fn(d)
        return p.exists() and p.stat().st_size > 0

    def path(self, fname_fn, d: date) -> Path:
        return self.raw / fname_fn(d)

    def _handshake(self, page: str) -> None:
        """NSE's /api/ endpoints answer only a client that has first loaded the site (cookies). Done once per page family per session."""
        if page in self._warm:
            return
        try:
            self.s.get(SITE + "/", timeout=20)
            if page:
                time.sleep(0.5)
                self.s.get(SITE + page, timeout=20)
        except requests.RequestException as e:
            logger.info("nse: handshake %s failed: %s", page or "/", e)
        self._warm.add(page)

    def api(self, path: str, page: str = "") -> object | None:
        """GET SITE+path as JSON (after the cookie handshake), or None. `page` is the site page whose cookies the endpoint expects."""
        self._handshake(page)
        try:
            r = self.s.get(SITE + path, timeout=40)
            return r.json() if r.status_code == 200 and r.content else None
        except (requests.RequestException, ValueError) as e:
            logger.info("nse: %s failed: %s", path, e)
            return None
        finally:
            self._pause()


# ------------------------------------------------------------------------------------------------------------------------ number helpers
def num(v) -> float | None:
    """'1,234.50' -> 1234.5; '-', '' and anything else unreadable -> None."""
    if v is None:
        return None
    v = str(v).strip().replace(",", "")
    if v in ("", "-", "--", "NA", "nan"):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def whole(v) -> int | None:
    x = num(v)
    return None if x is None else int(round(x))


def iso(d: date) -> str:
    return d.isoformat()


def session_date(text: str) -> str:
    """'04-Nov-2026' or '04-11-2026' -> '2026-11-04'."""
    text = text.strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text.title() if fmt == "%d-%b-%Y" else text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"unreadable date {text!r}")


# ------------------------------------------------------------------------------------------------------------------------ parsers
def read_cash(path: Path, symbols: set[str] | None = None) -> list[dict]:
    """The cash bhavcopy's EQ rows (F&O stocks only when `symbols` is given). Its columns carry stray spaces, hence skipinitialspace and the strip."""
    out = []
    with open(path, newline="", encoding="utf-8", errors="ignore") as fh:
        for row in csv.DictReader(fh, skipinitialspace=True):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            if row.get("SERIES") != "EQ":
                continue
            sym = row["SYMBOL"]
            if symbols is not None and sym not in symbols:
                continue
            out.append(dict(
                symbol=sym, date=session_date(row["DATE1"]), prev_close=num(row.get("PREV_CLOSE")), open=num(row.get("OPEN_PRICE")),
                high=num(row.get("HIGH_PRICE")), low=num(row.get("LOW_PRICE")), close=num(row.get("CLOSE_PRICE")), vwap=num(row.get("AVG_PRICE")),
                volume=whole(row.get("TTL_TRD_QNTY")), delivered=whole(row.get("DELIV_QTY")), delivery_pct=num(row.get("DELIV_PER")),
                trades=whole(row.get("NO_OF_TRADES")), turnover_lacs=num(row.get("TURNOVER_LACS"))))
    return out


def read_fo(path: Path) -> list[dict]:
    """The stock-futures (STF) rows of the F&O bhavcopy. Open interest stays in shares, as NSE reports it; volume is in contracts."""
    out = []
    with zipfile.ZipFile(path) as z:
        with z.open(z.namelist()[0]) as fh:
            for row in csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore", newline="")):
                if row.get("FinInstrmTp") != "STF":
                    continue
                out.append(dict(
                    symbol=row["TckrSymb"].strip(), date=row["TradDt"].strip(), expiry=row["XpryDt"].strip(), lot=whole(row.get("NewBrdLotQty")),
                    open=num(row.get("OpnPric")), high=num(row.get("HghPric")), low=num(row.get("LwPric")), close=num(row.get("ClsPric")),
                    settle=num(row.get("SttlmPric")), prev_close=num(row.get("PrvsClsgPric")), underlying=num(row.get("UndrlygPric")),
                    oi=whole(row.get("OpnIntrst")), d_oi=whole(row.get("ChngInOpnIntrst")), volume=whole(row.get("TtlTradgVol")),
                    value=num(row.get("TtlTrfVal")), trades=whole(row.get("TtlNbOfTxsExctd"))))
    return out


def read_indices(path: Path) -> list[dict]:
    out = []
    with open(path, newline="", encoding="utf-8", errors="ignore") as fh:
        for row in csv.DictReader(fh):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            if not row.get("Index Name") or not row.get("Index Date"):
                continue
            out.append(dict(name=row["Index Name"], date=session_date(row["Index Date"]), open=num(row.get("Open Index Value")),
                            high=num(row.get("High Index Value")), low=num(row.get("Low Index Value")), close=num(row.get("Closing Index Value")),
                            change_pct=num(row.get("Change(%)")), pe=num(row.get("P/E")), pb=num(row.get("P/B")), div_yield=num(row.get("Div Yield"))))
    return out


def read_participants(path: Path) -> dict[str, dict[str, int]]:
    """{'FII': {'Future Index Long': 123, ...}, 'Client': {...}, 'DII': ..., 'Pro': ..., 'TOTAL': ...}. The file has a title line above its header."""
    text = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    start = next((i for i, line in enumerate(text) if line.lstrip('"').startswith("Client Type")), None)
    if start is None:
        return {}
    out = {}
    reader = csv.reader(text[start:])
    head = [h.strip() for h in next(reader)]
    for row in reader:
        if len(row) < len(head) or not row[0].strip():
            continue
        out[row[0].strip()] = {head[i]: (whole(row[i]) or 0) for i in range(1, len(head))}
    return out


def read_mwpl(path: Path) -> list[dict]:
    out = []
    with zipfile.ZipFile(path) as z:
        name = next((n for n in z.namelist() if n.lower().endswith(".csv")), None)
        if not name:
            return out
        text = z.read(name).decode("utf-8", "ignore")
    for row in csv.DictReader(io.StringIO(text), skipinitialspace=True):
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        if not row.get("NSE Symbol"):
            continue
        out.append(dict(date=session_date(row["Date"]), symbol=row["NSE Symbol"], mwpl=whole(row.get("MWPL")), oi=whole(row.get("Open Interest")),
                        fut_equiv_oi=num(row.get("Future Equivalent Open Interest")), limit_next=whole(row.get("Limit for Next Day"))))
    return out


def read_ban(path: Path) -> tuple[str | None, list[str]]:
    """(the trading day the list applies to, the symbols in it)."""
    day, syms = None, []
    for line in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
        m = re.search(r"(\d{2}-[A-Za-z]{3}-\d{4})", line)
        if m and day is None and "ban" in line.lower():
            day = session_date(m.group(1))
        m = re.match(r"^\s*\d+\s*,\s*(.+?)\s*$", line)
        if m:
            syms.append(m.group(1))
    return day, syms


def read_holidays(data: object) -> list[dict]:
    """The weekday trading holidays from NSE's holiday master: [{date, event}]. Weekend entries are special sessions (Muhurat), not holidays."""
    out, seen = [], set()
    if not isinstance(data, dict):
        return out
    for key in ("FO", "CM"):
        for x in data.get(key) or []:
            try:
                d = datetime.strptime(x["tradingDate"], "%d-%b-%Y")
            except (KeyError, ValueError):
                continue
            if d.weekday() < 5 and d.date() not in seen:
                seen.add(d.date())
                out.append(dict(date=d.strftime("%Y-%m-%d"), event=(x.get("description") or "").strip()))
    return sorted(out, key=lambda r: r["date"])


# ------------------------------------------------------------------------------------------------------------------------ filings, actions, meetings
def read_announcements(data: object, symbol: str) -> list[dict]:
    out = []
    for r in data if isinstance(data, list) else []:
        try:
            dt = datetime.strptime(r["an_dt"], "%d-%b-%Y %H:%M:%S")
        except (KeyError, ValueError):
            continue
        url = (r.get("attchmntFile") or "").strip()
        out.append(dict(symbol=symbol, date=dt.strftime("%Y-%m-%d"), time=dt.strftime("%H:%M"), kind="filing", title=(r.get("desc") or "").strip(),
                        text=" ".join((r.get("attchmntText") or "").split())[:700], url=url if url.lower().startswith(("http://", "https://")) else None))
    return out


def read_actions(data: object, symbol: str) -> list[dict]:
    out = []
    for r in data if isinstance(data, list) else []:
        raw = (r.get("exDate") or r.get("recDate") or "").strip()
        try:
            d = session_date(raw)
        except ValueError:
            continue
        out.append(dict(symbol=symbol, date=d, time="", kind="action", title=(r.get("subject") or "").strip(),
                        text=f"ex-date {r.get('exDate') or '—'} · record date {r.get('recDate') or '—'}", url=None))
    return out


def read_meetings(data: object, symbols: set[str]) -> list[dict]:
    """Board meetings from NSE's event calendar: results dates and what the meeting will consider."""
    out = []
    for r in data if isinstance(data, list) else []:
        sym = (r.get("symbol") or "").strip()
        if sym not in symbols:
            continue
        try:
            d = session_date(r["date"])
        except (KeyError, ValueError):
            continue
        out.append(dict(symbol=sym, date=d, time="", kind="meeting", title=(r.get("purpose") or "").strip(),
                        text=" ".join((r.get("bm_desc") or "").split())[:500], url=None))
    return out


# ------------------------------------------------------------------------------------------------------------------------ named deals
# Who traded is read from the client name. Funds, insurers, banks and foreign investors count as institutions; trading firms (mostly same-day
# round trips) and everyone else do not. The same reading the Smart Money Tracker uses.
_FUNDLIKE = re.compile(r"MUTUAL FUND|\bMF\b|\bAIF\b|\bFUNDS?\b|ASSET MANAGEMENT|INSURANCE|ASSURANCE|PENSION|PROVIDENT|SOVEREIGN|GOVERNMENT OF|"
                       r"MONETARY AUTHORITY|INVESTMENT AUTHORITY|SICAV", re.I)
_TRADER = re.compile(r"TRADING|RESEARCH|BROKING|FINSOL|ALGO|\bHRTI\b|QE SECURITIES|NK SECURITIES|ALPHAGREP|QUADEYE|MICROCURVES|SILVERLEAF|IRAGE|"
                     r"JUNOMONETA|SHARE INDIA", re.I)
_FOREIGN = re.compile(r"\bPTE\b|\bPLC\b|\bLLC\b|\bL\.?P\.?$|MAURITIUS|\bS\.?A\.?$|\bAG\b|GMBH|\bN\.?V\.?$|\bINC\.?$|\bBANK\b|SOCIETE GENERALE|BNP PARIBAS|"
                      r"GOLDMAN|MORGAN STANLEY|J\.? ?P\.? ?MORGAN|MERRILL|BOFA|CITIGROUP|NOMURA|\bUBS\b|HSBC|CLSA|BARCLAYS|VANGUARD|BLACKROCK|FIDELITY|"
                      r"NORGES|\bGIC\b|TEMASEK", re.I)


def who(client: str) -> str:
    return ("Institution" if _FUNDLIKE.search(client) else "Trading firm" if _TRADER.search(client) else "Institution" if _FOREIGN.search(client) else "Other")


def read_deals_history(data: object, symbol: str, kind: str) -> list[dict]:
    """NSE's historical bulk/block report for one symbol (`kind` is 'bulk' or 'block')."""
    out = []
    for x in (data or {}).get("data", []) if isinstance(data, dict) else []:
        if x.get("BD_SYMBOL") != symbol:
            continue
        try:
            out.append(dict(date=session_date(x["BD_DT_DATE"]), symbol=symbol, kind=kind, client=(x.get("BD_CLIENT_NAME") or "").strip(),
                            side=x["BD_BUY_SELL"], qty=int(float(x["BD_QTY_TRD"])), price=float(x["BD_TP_WATP"])))
        except (KeyError, ValueError):
            continue
    return out


def read_deals_snapshot(data: object, symbols: set[str]) -> list[dict]:
    """NSE's latest-day snapshot of bulk and block deals for the whole market, limited to `symbols`. NSE keeps only the latest day here, so the
    pull has to run every evening for the history to build up."""
    out = []
    if not isinstance(data, dict):
        return out
    for kind, key in (("bulk", "BULK_DEALS_DATA"), ("block", "BLOCK_DEALS_DATA")):
        for x in data.get(key) or []:
            if x.get("symbol") not in symbols:
                continue
            try:
                out.append(dict(date=session_date(x["date"]), symbol=x["symbol"], kind=kind, client=(x.get("clientName") or "").strip(),
                                side=x["buySell"], qty=int(float(x["qty"])), price=float(x["watp"])))
            except (KeyError, ValueError):
                continue
    return out


def mark_deals(rows: list[dict]) -> list[dict]:
    """Add `who` to each deal and flag round trips: a client that bought and sold within 10% of the same amount in one day made one."""
    both: dict[tuple, dict] = {}
    for r in rows:
        r["who"] = who(r["client"])
        both.setdefault((r["symbol"], r["date"], r["client"]), {"BUY": 0, "SELL": 0})[r["side"].upper()] += r["qty"]
    for r in rows:
        b = both[(r["symbol"], r["date"], r["client"])]
        r["round_trip"] = 1 if min(b["BUY"], b["SELL"]) >= 0.9 * max(b["BUY"], b["SELL"]) and max(b["BUY"], b["SELL"]) > 0 else 0
    return rows


def deals_url(symbol: str, kind: str, frm: date, to: date) -> str:
    return (f"/api/historicalOR/bulk-block-short-deals?optionType={kind}_deals&symbol={quote(symbol)}&from={frm:%d-%m-%Y}&to={to:%d-%m-%Y}")


# ------------------------------------------------------------------------------------------------------------------------ FII and DII cash flows
def fetch_flows(months: list[date]) -> dict[str, tuple[float, float]]:
    """{'2026-11-04': (fii_net, dii_net)} in rupees crore, from TapeTide's monthly reports (a compilation of NSE, BSE and SEBI figures). The
    per-stock FII/DII split does not exist daily; these are market totals."""
    out: dict[str, tuple[float, float]] = {}
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    for m in months:
        try:
            r = s.get(f"https://tapetide.com/insight/reports/fii-dii-flows/{m:%Y-%m}.md", timeout=40)
            r.raise_for_status()
        except requests.RequestException as e:
            logger.info("flows: %s failed: %s", m.strftime("%Y-%m"), e)
            continue
        text, i = r.text, r.text.find("### Every session in")
        if i < 0:
            continue
        for line in text[i:].splitlines()[1:]:
            if line.startswith("#"):
                break
            if line.startswith("|") and not line.startswith("| ---"):
                cells = [c.strip() for c in line.strip("|").split("|")]
                if len(cells) > 6 and re.match(r"\d{4}-\d{2}-\d{2}$", cells[0]):
                    try:
                        out[cells[0]] = (float(cells[3]), float(cells[6]))
                    except ValueError:
                        continue
        time.sleep(PAUSE)
    return out


def json_load(path: Path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None

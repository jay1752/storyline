"""Sector money flow: where its inputs come from (asked for on 31 Dec 2026; research in ~/fno-agents/reports/Sector money flow dashboard research.md).

The tracker already holds every daily number the tab needs. What it lacked was the grouping and the long history, and this module fetches those:

    sector map      NSE's Nifty 500 list (the Industry column: 20-odd names, the same ones NSDL uses) and each stock's Nifty 500 weight
    sector indices  members and weights of the indices laid over the industries (PSU Bank, Capital Markets, Defence ...)
    index history   daily closes (and P/E, P/B, yield) of those indices and the benchmarks back to 2012, from niftyindices.com
    index turnover  the Volume and Turnover columns of the all-indices files already on disk
    FPI by sector   NSDL's fortnightly sector-wise file, equity only: the one official "who" figure split by sector
    stock history   the long delivery file (Nov 2022 on) for every mapped stock, kept current from cash_day

Every fetch is checked for a real body before it is stored: niftyindices and NSDL both answer a wrong name with an error page and status 200.
Each step is soft: the pull calls refresh(), which returns warnings and never raises for one failed source.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import requests

from app.futures import nse, store

logger = logging.getLogger(__name__)

BENCH = "Nifty 500"
BENCHMARKS = ["Nifty 500", "Nifty 50", "Nifty Midcap 150", "Nifty Smallcap 250"]

# The second layer: sector indices over the industries. (name as index_day spells it, NSE tracker short name or None, constituent list file).
# The tracker gives members with weights; the list file is the fallback (members only) for the newer indices the tracker does not carry.
LAYER = [
    ("Nifty Bank", "NIFTY BANK", "ind_niftybanklist.csv"),
    ("Nifty Private Bank", "NIFTY PVT BANK", "ind_nifty_privatebanklist.csv"),
    ("Nifty PSU Bank", "NIFTY PSU BANK", "ind_niftypsubanklist.csv"),
    ("Nifty Financial Services Ex-Bank", "NIFTY FINSEREXBNK", None),
    ("Nifty Capital Markets", "NIFTY CAPITAL MKT", "ind_niftyCapitalMarkets_list.csv"),
    ("Nifty Insurance", None, "ind_niftyInsurance_list.csv"),
    ("Nifty NBFC", None, "ind_niftyNBFC_list.csv"),
    ("Nifty IT", "NIFTY IT", "ind_niftyitlist.csv"),
    ("Nifty India Digital", "NIFTY IND DIGITAL", None),
    ("Nifty Pharma", "NIFTY PHARMA", "ind_niftypharmalist.csv"),
    ("Nifty Healthcare Index", "NIFTY HEALTHCARE", None),
    ("Nifty Hospitals", None, "ind_niftyHospitals_list.csv"),
    ("Nifty Auto", "NIFTY AUTO", "ind_niftyautolist.csv"),
    ("Nifty EV & New Age Automotive", "NIFTY EV", None),
    ("Nifty FMCG", "NIFTY FMCG", "ind_niftyfmcglist.csv"),
    ("Nifty Consumer Durables", "NIFTY CONSR DURBL", None),
    ("Nifty India Consumption", "NIFTY CONSUMPTION", None),
    ("Nifty Metal", "NIFTY METAL", "ind_niftymetallist.csv"),
    ("Nifty Oil & Gas", "NIFTY OIL AND GAS", "ind_niftyoilgaslist.csv"),
    ("Nifty Energy", "NIFTY ENERGY", "ind_niftyenergylist.csv"),
    ("Nifty Power", None, "ind_niftyPower_list.csv"),
    ("Nifty Realty", "NIFTY REALTY", "ind_niftyrealtylist.csv"),
    ("Nifty Cement", "NIFTY CEMENT", "ind_niftyCement_list.csv"),
    ("Nifty Chemicals", "NIFTY CHEMICALS", "ind_niftyChemicals_list.csv"),
    ("Nifty Capital Goods", None, "ind_niftyCapitalGoods_list.csv"),
    ("Nifty India Defence", "NIFTY IND DEFENCE", "ind_niftyindiadefence_list.csv"),
    ("Nifty India Railways PSU", "NIFTY RAILWAYSPSU", None),
    ("Nifty Infrastructure", "NIFTY INFRA", "ind_niftyinfralist.csv"),
    ("Nifty Telecommunications", None, "ind_niftyTelecommunications_list.csv"),
    ("Nifty Media", "NIFTY MEDIA", "ind_niftymedialist.csv"),
    ("Nifty PSE", "NIFTY PSE", "ind_niftypselist.csv"),
    ("Nifty India Manufacturing", "NIFTY INDIA MFG", None),
]
LAYER_NAMES = [x[0] for x in LAYER]

NIFTYINDICES = "https://www.niftyindices.com"
NSDL = "https://www.fpi.nsdl.co.in/web"
NSDL_INDEX = NSDL + "/Reports/FPI_Fortnightly_Selection.aspx"
NSDL_FROM = "2022-04-30"      # the first fortnight on the present 22-sector classification; older files use other sectors
LONG_FILE = Path.home() / "fno-agents" / "data" / "hist" / "deliv_hist.csv.gz"
HIST_FROM = "01-Jan-2012"
HIST_ALIAS = {"Nifty Healthcare Index": "NIFTY HEALTHCARE"}      # niftyindices.com spells a few indices its own way
PAUSE = 0.5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _get(url: str, **kw) -> requests.Response | None:
    try:
        return requests.get(url, headers={"User-Agent": nse.UA, "Accept": "*/*"}, timeout=kw.pop("timeout", 45), **kw)
    except requests.RequestException as e:
        logger.info("sector: %s failed: %s", url, e)
        return None
    finally:
        time.sleep(PAUSE)


def _csv_rows(text: str) -> list[dict]:
    """Rows of a constituent list, or [] when the body is not one (an HTML error page comes back with status 200)."""
    if not text or not text.lstrip().lower().startswith("company name"):
        return []
    return [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(text))]


def _list(fname: str) -> list[dict]:
    for base in (nse.ARCHIVES + "/content/indices/", NIFTYINDICES + "/IndexConstituent/"):
        r = _get(base + fname)
        rows = _csv_rows(r.text) if r is not None and r.status_code == 200 else []
        if rows:
            return rows
    return []


def _tracker(client: nse.Client, short: str) -> dict[str, float]:
    d = client.api("/api/NextApi/apiClient/indexTrackerApi?functionName=getConstituents&&index=%s&&noofrecords=0" % quote(short))
    out = {}
    for x in (d or {}).get("data") or [] if isinstance(d, dict) else []:
        try:
            out[str(x["cmSymbol"]).strip()] = float(x["weightage"])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _log_changes(conn, index_name: str, new: set[str], day: str) -> None:
    old = {r[0] for r in conn.execute("SELECT symbol FROM index_member WHERE index_name = ?", (index_name,))} if index_name != BENCH else \
          {r[0] for r in conn.execute("SELECT symbol FROM sector_stock")}
    if not old:
        return      # the first load is not a change
    for s in new - old:
        conn.execute("INSERT OR IGNORE INTO member_log VALUES (?,?,?,?)", (index_name, s, day, "added"))
    for s in old - new:
        conn.execute("INSERT OR IGNORE INTO member_log VALUES (?,?,?,?)", (index_name, s, day, "removed"))


# ---------------------------------------------------------------------------------------------------------------- map and members
def refresh_map(conn, client: nse.Client) -> int:
    """The Nifty 500 list with industries, and each stock's weight in the index. Returns the number of stocks, 0 when the list did not come."""
    rows = [r for r in _list("ind_nifty500list.csv") if r.get("Symbol") and r.get("Industry")]
    if len(rows) < 400:
        return 0
    weights = _tracker(client, "NIFTY 500")
    day, now = date.today().isoformat(), _now()
    _log_changes(conn, BENCH, {r["Symbol"] for r in rows}, day)
    old_w = {r[0]: r[1] for r in conn.execute("SELECT symbol, weight FROM sector_stock")}
    conn.execute("DELETE FROM sector_stock")
    conn.executemany("INSERT INTO sector_stock (symbol, name, industry, isin, weight, updated) VALUES (?,?,?,?,?,?)",
                     [(r["Symbol"], r.get("Company Name"), r["Industry"], r.get("ISIN Code"), weights.get(r["Symbol"], old_w.get(r["Symbol"])), now) for r in rows])
    store.set_meta(conn, "sector_map_at", now)
    store.set_meta(conn, "sector_weights_ok", "1" if len(weights) > 400 else "0")
    conn.commit()
    return len(rows)


def refresh_members(conn, client: nse.Client) -> tuple[int, list[str]]:
    """Members (and weights where NSE's tracker has the index) of every layer index."""
    day, now, n, problems = date.today().isoformat(), _now(), 0, []
    for name, short, fname in LAYER:
        w = _tracker(client, short) if short else {}
        members = set(w)
        if not members and fname:
            members = {r["Symbol"] for r in _list(fname) if r.get("Symbol")}
        if len(members) < 3:
            problems.append(f"{name}: no member list")
            continue
        _log_changes(conn, name, members, day)
        conn.execute("DELETE FROM index_member WHERE index_name = ?", (name,))
        conn.executemany("INSERT INTO index_member (index_name, symbol, weight, updated) VALUES (?,?,?,?)", [(name, s, w.get(s), now) for s in sorted(members)])
        n += len(members)
    store.set_meta(conn, "sector_members_at", now)
    conn.commit()
    return n, problems


def universe(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT symbol FROM sector_stock UNION SELECT symbol FROM index_member")}


# ---------------------------------------------------------------------------------------------------------------- index history
_HDR = {"User-Agent": nse.UA, "Content-Type": "application/json; charset=UTF-8", "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest", "Origin": NIFTYINDICES, "Referer": NIFTYINDICES + "/reports/historical-data"}


def _post(fn: str, name: str, start: str, end: str) -> list[dict]:
    body = {"cinfo": json.dumps({"name": name, "startDate": start, "endDate": end, "indexName": name})}
    try:
        r = requests.post(f"{NIFTYINDICES}/BackPage/{fn}", headers=_HDR, data=json.dumps(body), timeout=90)
        j = r.json()
        j = json.loads(j["d"]) if isinstance(j, dict) and "d" in j else j
        return j if isinstance(j, list) else []
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        logger.info("sector: niftyindices %s %s failed: %s", fn, name, e)
        return []
    finally:
        time.sleep(PAUSE)


def _d(text: str) -> str | None:
    for f in ("%d %b %Y", "%d-%b-%Y", "%d %B %Y"):
        try:
            return datetime.strptime(text.strip(), f).date().isoformat()
        except ValueError:
            continue
    return None


def refresh_index_hist(conn, names: list[str] | None = None, full: bool = False) -> tuple[int, list[str]]:
    """Closes and valuations of each index: everything from 2012 the first time (or with full=True), afterwards only from the last stored day."""
    n, problems = 0, []
    end = date.today().strftime("%d-%b-%Y")
    for name in names or (BENCHMARKS + LAYER_NAMES):
        last = None if full else conn.execute("SELECT MAX(date) FROM index_hist WHERE name = ?", (name,)).fetchone()[0]
        start = (date.fromisoformat(last) - timedelta(days=7)).strftime("%d-%b-%Y") if last else HIST_FROM
        site = HIST_ALIAS.get(name, name.upper())
        rows = _post("getHistoricaldatatabletoString", site, start, end)
        got = [(name, _d(r.get("HistoricalDate", "")), nse.num(r.get("CLOSE"))) for r in rows]
        got = [g for g in got if g[1] and g[2]]
        if not got:
            if not last:
                problems.append(f"{name}: no history")
            continue
        conn.executemany("INSERT INTO index_hist (name, date, close) VALUES (?,?,?) ON CONFLICT(name, date) DO UPDATE SET close = excluded.close", got)
        n += len(got)
        pe = _post("getpepbHistoricaldataDBtoString", site, start, end)
        vals = [(nse.num(r.get("pe")), nse.num(r.get("pb")), nse.num(r.get("divYield")), name, _d(r.get("DATE", ""))) for r in pe]
        conn.executemany("UPDATE index_hist SET pe = ?, pb = ?, div_yield = ? WHERE name = ? AND date = ?", [v for v in vals if v[4]])
        conn.commit()
    # the newest sessions are in index_day before niftyindices has them: copy across so the two never disagree on the last day
    conn.execute("""INSERT INTO index_hist (name, date, close, pe, pb, div_yield) SELECT name, date, close, pe, pb, div_yield FROM index_day
                    WHERE close IS NOT NULL AND name IN (SELECT DISTINCT name FROM index_hist)
                    ON CONFLICT(name, date) DO UPDATE SET close = excluded.close, pe = COALESCE(excluded.pe, pe), pb = COALESCE(excluded.pb, pb),
                    div_yield = COALESCE(excluded.div_yield, div_yield)""")
    store.set_meta(conn, "sector_index_hist_at", _now())
    conn.commit()
    return n, problems


def refresh_index_turn(conn) -> int:
    """Volume and Turnover of every index from the all-indices files in the raw folder that are not yet read."""
    have = {r[0] for r in conn.execute("SELECT DISTINCT date FROM index_turn")}
    n = 0
    for p in sorted(store.raw_dir().glob("ind_close_all_*.csv")):
        m = re.search(r"(\d{2})(\d{2})(\d{4})", p.name)
        if not m or f"{m.group(3)}-{m.group(2)}-{m.group(1)}" in have:
            continue
        rows = []
        with open(p, newline="", encoding="utf-8", errors="ignore") as fh:
            for row in csv.DictReader(fh):
                row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
                if row.get("Index Name") and row.get("Index Date"):
                    turn = next((row[k] for k in row if k.lower().startswith("turnover")), None)
                    rows.append((row["Index Name"], nse.session_date(row["Index Date"]), nse.num(row.get("Volume")), nse.num(turn)))
        conn.executemany("INSERT OR REPLACE INTO index_turn (name, date, volume, turnover_cr) VALUES (?,?,?,?)", rows)
        n += len(rows)
    conn.commit()
    return n


# ---------------------------------------------------------------------------------------------------------------- NSDL: FPI by sector
_OPT = re.compile(r'<option[^>]*value="([^"]+)"[^>]*>([^<]*)</option>', re.I)
_TR = re.compile(r"<tr[^>]*>(.*?)</tr>", re.I | re.S)
_TD = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")


def norm_sector(s: str) -> str:
    """NSDL writes 'Oil, Gas & Consumable Fuels' where NSE's list has 'Oil Gas & Consumable Fuels': compare without punctuation."""
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _period(label: str) -> str | None:
    label = re.sub(r"\s+", " ", label.strip().replace(",", ", ")).title()
    for f in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(label, f).date().isoformat()
        except ValueError:
            continue
    return None


def parse_fpi(html: str) -> list[tuple[str, float | None, float | None]]:
    """(sector, equity net investment of the fortnight, equity assets at its end), rupees crore. Each sector row is serial, name, then eight equal
    blocks: assets before (rupees, dollars), the previous fortnight's flow (rupees, dollars), this fortnight's flow, assets now. Equity leads each block."""
    out = []
    for tr in _TR.findall(html):
        cells = [re.sub(r"\s+", " ", _TAG.sub("", c).replace("&amp;", "&").replace("&nbsp;", " ")).strip() for c in _TD.findall(tr)]
        if len(cells) < 18 or not cells[0].isdigit() and "total" not in cells[1].lower() and "total" not in cells[0].lower():
            continue
        if not cells[0].isdigit():      # the Grand Total row has no serial number
            cells = [""] + cells if (len(cells) - 1) % 8 == 0 else cells
        width = (len(cells) - 2) // 8
        if width < 1 or (len(cells) - 2) % 8:
            continue
        out.append((cells[1], nse.num(cells[2 + 4 * width]), nse.num(cells[2 + 6 * width])))
    return out


def refresh_fpi(conn, since: str = NSDL_FROM) -> tuple[int, list[str]]:
    """Fetch every fortnight file on NSDL's list that is not yet stored. File names are irregular, so they are read from the list, never built."""
    r = _get(NSDL_INDEX)
    if r is None or r.status_code != 200:
        return 0, ["NSDL: the fortnight list did not load"]
    have = {x[0] for x in conn.execute("SELECT DISTINCT period_end FROM fpi_sector")}
    n, problems = 0, []
    for path, label in _OPT.findall(r.text):
        period = _period(label)
        if not period or period < since or period in have or "Sector" not in path and "Secor" not in path:
            continue
        f = _get(NSDL + path.lstrip("~"))
        rows = parse_fpi(f.text) if f is not None and f.status_code == 200 and len(f.content) > 5000 else []
        if len(rows) < 15:
            problems.append(f"NSDL {period}: file not readable")
            continue
        try:
            published = parsedate_to_datetime(f.headers["Last-Modified"]).date().isoformat()
        except (KeyError, TypeError, ValueError):
            published = None
        conn.executemany("INSERT OR REPLACE INTO fpi_sector (sector, period_end, published, equity_net, equity_auc) VALUES (?,?,?,?,?)",
                         [(s, period, published, net, auc) for s, net, auc in rows])
        n += len(rows)
        conn.commit()
    store.set_meta(conn, "sector_fpi_at", _now())
    conn.commit()
    return n, problems[:5]


# ---------------------------------------------------------------------------------------------------------------- stock history
def backfill_eq(conn, symbols: set[str] | None = None) -> int:
    """Load the long delivery file (every EQ stock from Nov 2022) for the mapped stocks. Only symbols with no stored history are read, so it is cheap to repeat."""
    want = symbols or universe(conn)
    have = {r[0] for r in conn.execute("SELECT symbol FROM eq_hist GROUP BY symbol HAVING COUNT(*) > 100")}
    need = want - have
    if not need or not LONG_FILE.exists():
        return 0
    rows = []
    with gzip.open(LONG_FILE, "rt", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["symbol"] in need:
                rows.append((r["symbol"], r["date"], nse.num(r["prev_close"]), nse.num(r["close"]), nse.num(r["avg_price"]), nse.num(r["ttl_trd_qnty"]), nse.num(r["deliv_qty"])))
    conn.executemany("INSERT OR IGNORE INTO eq_hist (symbol, date, prev_close, close, vwap, volume, delivered) VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()
    return len(rows)


def sync_eq(conn) -> int:
    """Bring eq_hist up to the stored sessions from cash_day (which holds every EQ stock for the sessions the tracker keeps)."""
    cur = conn.execute("""INSERT INTO eq_hist (symbol, date, prev_close, close, vwap, volume, delivered)
                          SELECT c.symbol, c.date, c.prev_close, c.close, c.vwap, c.volume, c.delivered FROM cash_day c
                          WHERE c.symbol IN (SELECT symbol FROM sector_stock UNION SELECT symbol FROM index_member)
                          ON CONFLICT(symbol, date) DO UPDATE SET prev_close = excluded.prev_close, close = excluded.close, vwap = excluded.vwap,
                          volume = excluded.volume, delivered = excluded.delivered""")
    conn.commit()
    return cur.rowcount or 0


# ---------------------------------------------------------------------------------------------------------------- the daily step
WEEKLY_S = 6 * 86400


def _stale(conn, key: str, seconds: float) -> bool:
    v = store.get_meta(conn, key)
    try:
        return v is None or (datetime.now(timezone.utc) - datetime.fromisoformat(v)).total_seconds() > seconds
    except ValueError:
        return True


def refresh(conn, client: nse.Client | None = None, force: bool = False) -> tuple[int, list[str]]:
    """What the nightly pull runs: weights and members (daily for weights, they are one call per index), index history, turnover, NSDL, stock rows.
    Returns (rows written, warnings). Each source fails on its own."""
    client = client or nse.Client(store.raw_dir())
    n, warnings = 0, []

    def step(label, fn):
        nonlocal n
        try:
            got = fn()
            if isinstance(got, tuple):
                n += got[0]
                warnings.extend(f"sector {label}: {p}" for p in got[1])
            else:
                n += got or 0
                if got == 0 and label == "map":
                    warnings.append("sector map: the Nifty 500 list did not come; the stored map is kept")
        except Exception as e:  # noqa: BLE001 - an extra: the day's core rows are already stored
            conn.rollback()
            warnings.append(f"sector {label}: {e}")

    if force or _stale(conn, "sector_map_at", 20 * 3600):
        step("map", lambda: refresh_map(conn, client))
    if force or _stale(conn, "sector_members_at", 20 * 3600):
        step("members", lambda: refresh_members(conn, client))
    step("stock history", lambda: backfill_eq(conn))
    step("stock rows", lambda: sync_eq(conn))
    step("index turnover", lambda: refresh_index_turn(conn))
    behind = conn.execute("SELECT COALESCE((SELECT MAX(date) FROM index_hist), '') < COALESCE((SELECT MAX(date) FROM eq_hist), '')").fetchone()[0]
    if force or behind or _stale(conn, "sector_index_hist_at", 20 * 3600):      # behind: a second pull on the same day must still bring the index closes up to the stock rows
        step("index history", lambda: refresh_index_hist(conn))
    if force or _stale(conn, "sector_fpi_at", 20 * 3600):
        step("FPI", lambda: refresh_fpi(conn))
    return n, warnings

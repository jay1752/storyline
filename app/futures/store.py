"""The futures tracker's own SQLite file, data/futures.db, and the raw NSE files it was built from (data/futures/raw/).

A separate file on purpose: the tracker is local-only, so none of it may reach the deployed databases; it adds about 200 stocks a day, which the
6 GB market.db has no use for; and its pull must never queue behind the ingestion jobs for market.db's single write lock.

Rows are kept as NSE reports them (open interest in shares, volume in contracts, prices unadjusted). Lots, ratios, day types and indicators are
worked out when a page is built, from these rows, so a changed rule never leaves stale numbers behind. Same journal mode as app/db.py: the
default rollback journal, never WAL (see the note on _connect there).
"""
import sqlite3
from pathlib import Path

from app.db import DATA_DIR

FUTURES_DB = DATA_DIR / "futures.db"
RAW_DIR = DATA_DIR / "futures" / "raw"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- A trading day whose NSE files are stored. A day counts once its F&O bhavcopy is out (about 7 pm IST).
CREATE TABLE IF NOT EXISTS session (
    date       TEXT PRIMARY KEY,
    pulled_at  TEXT NOT NULL,        -- UTC
    n_stocks   INTEGER               -- F&O stocks in that day's file
);

-- NSE cash bhavcopy (sec_bhavdata_full), EQ series, F&O stocks only.
CREATE TABLE IF NOT EXISTS cash_day (
    symbol        TEXT NOT NULL,     -- NSE code without the exchange prefix: MAXHEALTH, M&M
    date          TEXT NOT NULL,
    prev_close    REAL, open REAL, high REAL, low REAL, close REAL,
    vwap          REAL,              -- NSE's AVG_PRICE
    volume        INTEGER,           -- shares traded
    delivered     INTEGER,           -- shares delivered (taken home, not squared off the same day)
    delivery_pct  REAL,
    trades        INTEGER,
    turnover_lacs REAL,
    PRIMARY KEY (symbol, date)
);
CREATE INDEX IF NOT EXISTS idx_cash_day_date ON cash_day(date);

-- NSE F&O bhavcopy, stock futures: one row per contract per day.
CREATE TABLE IF NOT EXISTS fut_day (
    symbol     TEXT NOT NULL,
    date       TEXT NOT NULL,
    expiry     TEXT NOT NULL,
    lot        INTEGER,              -- NewBrdLotQty on that row (NSE revises lot sizes, sometimes for far months only)
    open REAL, high REAL, low REAL, close REAL, settle REAL, prev_close REAL,
    underlying REAL,                 -- the stock's own close as NSE's F&O file states it
    oi         INTEGER,              -- open interest in SHARES
    d_oi       INTEGER,              -- change in open interest, shares
    volume     INTEGER,              -- contracts traded
    value      REAL,                 -- traded value, rupees
    trades     INTEGER,
    PRIMARY KEY (symbol, date, expiry)
);
CREATE INDEX IF NOT EXISTS idx_fut_day_date ON fut_day(date);

-- What the contracts of one stock add up to on one day, in shares. d_oi counts only contracts still open that day (expired ones left out).
CREATE TABLE IF NOT EXISTS fut_agg (
    symbol   TEXT NOT NULL,
    date     TEXT NOT NULL,
    oi_all   INTEGER,                -- all-month open interest, shares
    d_oi     INTEGER,                -- fresh open interest added (+) or removed (-), shares; NULL on a stock's first day
    vol_qty  INTEGER,                -- futures volume, shares (contracts x each row's lot)
    cls      TEXT,                   -- LB long buildup | SC short covering | SB short buildup | LU long unwinding
    PRIMARY KEY (symbol, date)
);

-- NSE's all-indices close file: Nifty 50, India VIX and every sector index.
CREATE TABLE IF NOT EXISTS index_day (
    name TEXT NOT NULL, date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, change_pct REAL, pe REAL, pb REAL, div_yield REAL,
    PRIMARY KEY (name, date)
);

-- The market on one day: FII and DII cash flows, participant positions, and how many F&O stocks fell in each day type.
CREATE TABLE IF NOT EXISTS market_day (
    date TEXT PRIMARY KEY,
    fii_cash REAL, dii_cash REAL,                      -- rupees crore (TapeTide's compilation of exchange data)
    fii_idx_long INTEGER, fii_idx_short INTEGER,       -- NSE participant-wise open interest, contracts
    fii_stk_long INTEGER, fii_stk_short INTEGER,
    fii_call_long INTEGER, fii_call_short INTEGER, fii_put_long INTEGER, fii_put_short INTEGER,
    client_idx_long INTEGER, client_idx_short INTEGER,
    participants_json TEXT,                            -- the whole table as NSE filed it
    lb INTEGER, sc INTEGER, sb INTEGER, lu INTEGER, n_fno INTEGER
);

-- One row per F&O stock per regular session, kept for years (cash_day and fut_day hold only the last weeks): the stock's own history for the long yardstick,
-- the own-percentile readings and the basis band (history.py). Backfilled by the importer, kept current by history.sync() after each pull.
-- Share counts and open interest are in shares; basis is the near-month future against the cash close, %; brk marks a split, bonus or demerger day.
CREATE TABLE IF NOT EXISTS hist_day (
    symbol TEXT NOT NULL, date TEXT NOT NULL,
    prev_close REAL, close REAL, volume REAL, delivered REAL,
    oi_all REAL, d_oi REAL, basis REAL, dte INTEGER, brk INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, date)
);

-- The market on one regular session, kept for years the same way: Nifty, India VIX, FII and DII cash flows, FII net stock-futures position and index
-- long/short ratio, and the share of F&O stocks building or covering longs.
CREATE TABLE IF NOT EXISTS mkt_hist (
    date TEXT PRIMARY KEY,
    nifty REAL, vix REAL, fii_cash REAL, dii_cash REAL, fii_stk_net REAL, fii_idx_ls REAL, bull_share REAL
);

-- Outside numbers that move foreign money (world.py): US 5- and 10-year yields in percent, Brent and WTI crude in dollars; finished daily closes.
CREATE TABLE IF NOT EXISTS world_day (
    name TEXT NOT NULL, date TEXT NOT NULL, close REAL,
    PRIMARY KEY (name, date)
);

-- Sector money flow tab (sector_src.py fills these, sector_calc.py reads them). Raw inputs only: every ranking is worked out when the page is built.
-- The sector map: every Nifty 500 stock with NSE's industry (the same 22 names NSDL's FPI file uses) and its Nifty 500 weight, the cap weight inside an industry.
CREATE TABLE IF NOT EXISTS sector_stock (
    symbol TEXT PRIMARY KEY, name TEXT, industry TEXT, isin TEXT, weight REAL, updated TEXT
);
-- Members of the sector indices laid over the industries (index_name as index_day spells it); weight in percent, NULL where NSE's tracker has no such index.
CREATE TABLE IF NOT EXISTS index_member (
    index_name TEXT NOT NULL, symbol TEXT NOT NULL, weight REAL, updated TEXT,
    PRIMARY KEY (index_name, symbol)
);
CREATE TABLE IF NOT EXISTS member_log (     -- a stock entering or leaving an index or the Nifty 500, as each refresh finds it
    index_name TEXT NOT NULL, symbol TEXT NOT NULL, date TEXT NOT NULL, change TEXT NOT NULL,   -- added | removed
    PRIMARY KEY (index_name, symbol, date, change)
);
CREATE TABLE IF NOT EXISTS index_hist (     -- long daily history of the sector indices and the benchmarks (niftyindices.com), closes; pe, pb and yield where fetched
    name TEXT NOT NULL, date TEXT NOT NULL, close REAL, pe REAL, pb REAL, div_yield REAL,
    PRIMARY KEY (name, date)
);
CREATE TABLE IF NOT EXISTS index_turn (     -- the Volume and Turnover (rupees crore) columns of NSE's all-indices file, which index_day does not keep
    name TEXT NOT NULL, date TEXT NOT NULL, volume REAL, turnover_cr REAL,
    PRIMARY KEY (name, date)
);
CREATE TABLE IF NOT EXISTS fpi_sector (     -- NSDL's fortnightly sector-wise FPI file, equity only, rupees crore; published = the file's own date
    sector TEXT NOT NULL, period_end TEXT NOT NULL, published TEXT, equity_net REAL, equity_auc REAL,
    PRIMARY KEY (sector, period_end)
);
CREATE TABLE IF NOT EXISTS eq_hist (        -- daily cash rows of every stock on the sector map, back to Nov 2022 (the long delivery file, then cash_day)
    symbol TEXT NOT NULL, date TEXT NOT NULL, prev_close REAL, close REAL, vwap REAL, volume REAL, delivered REAL,
    PRIMARY KEY (symbol, date)
);
CREATE INDEX IF NOT EXISTS idx_eq_hist_date ON eq_hist(date);

-- Position-limit use (MWPL) per stock, from NSE's combineoi file for each day.
CREATE TABLE IF NOT EXISTS mwpl_day (
    symbol TEXT NOT NULL, date TEXT NOT NULL,
    mwpl INTEGER, oi INTEGER, fut_equiv_oi REAL, limit_next INTEGER,
    PRIMARY KEY (symbol, date)
);

-- Stocks in the F&O ban on a trading day (NSE publishes the list the evening before).
CREATE TABLE IF NOT EXISTS ban_day (date TEXT NOT NULL, symbol TEXT NOT NULL, PRIMARY KEY (date, symbol));

-- Filings, corporate actions and board meetings, one row each.
CREATE TABLE IF NOT EXISTS event (
    symbol TEXT NOT NULL, date TEXT NOT NULL, time TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL,   -- filing | action | meeting
    title  TEXT NOT NULL DEFAULT '', text TEXT, url TEXT,
    PRIMARY KEY (symbol, date, time, kind, title)
);
CREATE INDEX IF NOT EXISTS idx_event_date ON event(date);

-- Named bulk and block deals.
CREATE TABLE IF NOT EXISTS deal (
    date TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL, client TEXT NOT NULL, side TEXT NOT NULL, qty INTEGER NOT NULL, price REAL,
    who TEXT, round_trip INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (date, symbol, kind, client, side, qty)
);

-- Exchange holidays, F&O expiries and anything added by hand.
CREATE TABLE IF NOT EXISTS calendar (date TEXT NOT NULL, kind TEXT NOT NULL, event TEXT NOT NULL, PRIMARY KEY (date, kind, event));

-- ---- the user's own side: what is tracked, the plan, the fills they log by hand, the agent runs ----
CREATE TABLE IF NOT EXISTS tracked (
    symbol TEXT PRIMARY KEY,
    bucket TEXT NOT NULL DEFAULT 'watching',   -- open | planned | watching
    name TEXT, group_name TEXT, sector_index TEXT,
    note TEXT, added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plan (
    symbol TEXT PRIMARY KEY,
    status TEXT,                  -- waiting | check | blocked | hold | none
    headline TEXT,                -- one line for the list
    summary TEXT,                 -- the plan in plain words
    contract TEXT, lots INTEGER, risk_note TEXT,
    levels_json TEXT,             -- [{label, price, kind: buy|stop|target|confirm|note}]
    triggers_json TEXT,           -- [{label, detail, check: {type, value}}]
    exits TEXT, sizing TEXT, source TEXT, updated_at TEXT
);

CREATE TABLE IF NOT EXISTS fill (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL, date TEXT NOT NULL,
    kind TEXT NOT NULL,           -- buy | sell | note
    lots INTEGER, price REAL, contract TEXT, note TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fill_symbol ON fill(symbol, date);

CREATE TABLE IF NOT EXISTS agent_run (
    run_id TEXT PRIMARY KEY,      -- the TradingAgents service's run id, or fno4:<date>:<SYMBOL> for a /fno-4agent run kept in the user's files
    symbol TEXT NOT NULL, trade_date TEXT, started_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'service',    -- service | fno-4agent
    status TEXT, rating TEXT, summary TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_run_symbol ON agent_run(symbol, started_at);

CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT);

-- the money-flow score as at each session's close, written after each pull (streak.py): the only derived figure kept, because "day N at +4" needs its history
CREATE TABLE IF NOT EXISTS score_day (symbol TEXT NOT NULL, date TEXT NOT NULL, score INTEGER, PRIMARY KEY (symbol, date));
CREATE INDEX IF NOT EXISTS idx_score_day_date ON score_day(date);
"""


class _Conn(sqlite3.Connection):
    """`with connect() as conn:` commits (or rolls back) and then closes, so a request never leaves a connection open."""

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    """A connection to futures.db, created with its tables on first use. One per caller; use it as `with connect() as conn:`."""
    FUTURES_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(FUTURES_DB, timeout=60, factory=_Conn)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def raw_dir() -> Path:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    return RAW_DIR


def get_meta(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key: str, value) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, None if value is None else str(value)))


def get_setting(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key: str, value) -> None:
    if value is None or value == "":
        conn.execute("DELETE FROM setting WHERE key = ?", (key,))
    else:
        conn.execute("INSERT INTO setting (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))

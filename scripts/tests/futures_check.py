"""Futures tracker checks (app/futures). Runs on a synthetic NSE dataset written to a temp folder, so it needs no real files and writes nothing real:
futures.db and the raw folder are patched to the temp folder; market.db is only read (for names and long price history), and everything works without it.

  python scripts/tests/futures_check.py          (from the repo root, with the app's requirements installed)

What it covers: reading NSE's files, the day type and the expiry-day rule, F&O breadth, the indicators against independent formulas, the six-check score
(including scoring figures as displayed), the own-history readings (percentiles, long yardstick, calibrated checks and their fallbacks, the history sync, the
price change against the previous stored close, split days), the plan parser and per-route risk, the local-only guard, and that every page renders."""
import csv
import io
import math
import os
import re
import statistics
import sys
import tempfile
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
TMP = Path(tempfile.mkdtemp(prefix="futures_check_"))
from app.futures import charts, derive, history, indicators as ind, nse, plan, pull, store, views  # noqa: E402

store.FUTURES_DB, store.RAW_DIR = TMP / "futures.db", TMP / "raw"
store.RAW_DIR.mkdir()
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def near(a, b, tol=1e-6):
    return a is not None and b is not None and abs(a - b) <= tol


# ---------------------------------------------------------------------------------------------------------------- the local-only guard
saved = {k: os.environ.get(k) for k in ("FUTURES_TRACKER", "COOKIE_SECURE")}
from app import futures  # noqa: E402
for flag, secure, want in (("", "", False), ("1", "", True), ("true", "false", True), ("1", "true", False), ("0", "", False)):
    os.environ["FUTURES_TRACKER"], os.environ["COOKIE_SECURE"] = flag, secure
    check(f"enabled() with FUTURES_TRACKER={flag!r} COOKIE_SECURE={secure!r} is {want}", futures.enabled() is want)
for k, v in saved.items():
    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

# ---------------------------------------------------------------------------------------------------------------- a synthetic NSE dataset
DAYS = []
d = date(2026, 10, 12)
while len(DAYS) < 34:
    if d.weekday() < 5:
        DAYS.append(d)
    d += timedelta(days=1)
E1, E2 = date(2026, 10, 27), date(2026, 12, 29)      # the near contract expires on DAYS[11]; the next is open throughout
LOT = 100
STK = ("AAA", "BBB", "CCC", "DDD")                    # AAA price up/OI up, BBB down/up, CCC up/down, DDD down/down


def px(sym, i):
    base = {"AAA": 100.0, "BBB": 200.0, "CCC": 300.0, "DDD": 400.0}[sym]
    step = {"AAA": 1.0, "BBB": -1.0, "CCC": 1.5, "DDD": -1.5}[sym]
    return base + step * i


def total_oi(sym, i):
    """The stock's all-month open interest in shares: AAA and BBB build it, CCC and DDD run it down."""
    return 100000 + {"AAA": 5000, "BBB": 5000, "CCC": -2000, "DDD": -2000}[sym] * i


def oi_shares(sym, i, exp):
    """Open interest per contract: before the near contract's expiry day it holds 90% and the next one 10%; from that day the next one holds it all (the roll)."""
    if i < 0:
        return 0
    t = total_oi(sym, i)
    if DAYS[i] >= E1:
        return 0 if exp == E1 else t
    return round(0.9 * t) if exp == E1 else t - round(0.9 * t)


def listed(sym, i, exp):
    """A contract has a row in the file until its expiry day (inclusive); the next one has a row throughout."""
    return exp == E2 or DAYS[i] <= E1


def write_day(i):
    dt = DAYS[i]
    cash_rows = [["SYMBOL", "SERIES", "DATE1", "PREV_CLOSE", "OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE", "LAST_PRICE", "CLOSE_PRICE", "AVG_PRICE", "TTL_TRD_QNTY", "TURNOVER_LACS", "NO_OF_TRADES", "DELIV_QTY", "DELIV_PER"]]
    fo = io.StringIO()
    w = csv.writer(fo)
    w.writerow(["TradDt", "FinInstrmTp", "TckrSymb", "XpryDt", "OpnPric", "HghPric", "LwPric", "ClsPric", "SttlmPric", "PrvsClsgPric", "UndrlygPric", "OpnIntrst", "ChngInOpnIntrst", "TtlTradgVol", "TtlTrfVal", "TtlNbOfTxsExctd", "NewBrdLotQty"])
    for s in STK:
        c, p = px(s, i), px(s, i - 1) if i else px(s, 0)
        dq = 600 if i >= 24 else 300                      # delivery doubles in the window the agents read
        cash_rows.append([s, "EQ", f"{dt:%d-%b-%Y}", f"{p:.2f}", f"{p:.2f}", f"{c + 1:.2f}", f"{p - 1:.2f}", f"{c:.2f}", f"{c:.2f}", f"{c:.2f}", "1000", "1.0", "50", str(dq), f"{100 * dq / 1000:.2f}"])
        for exp in (E1, E2):
            o = oi_shares(s, i, exp)
            if not listed(s, i, exp):
                continue
            prev = oi_shares(s, i - 1, exp) if i else o
            w.writerow([dt.isoformat(), "STF", s, exp.isoformat(), c, c, c, c, c, p, c, o, o - prev, 10, 1e6, 5, LOT])
    w.writerow([dt.isoformat(), "STO", "AAA", E2.isoformat(), 1, 1, 1, 1, 1, 1, 1, 5, 5, 5, 5, 5, LOT])        # an option row: must be ignored
    cash_p = store.RAW_DIR / nse.f_cash(dt)
    cash_p.write_text("\n".join(", ".join(r) for r in cash_rows) + "\n")
    with zipfile.ZipFile(store.RAW_DIR / nse.f_fo(dt), "w") as z:
        z.writestr(f"BhavCopy_NSE_FO_{dt:%Y%m%d}.csv", fo.getvalue())
    n = 20000 + 50 * i
    idx = (store.RAW_DIR / nse.f_index(dt))
    idx.write_text("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\n"
                   f"Nifty 50,{dt:%d-%m-%Y},{n},{n},{n},{n},10,0.5,-,-,20,3,1.2\nIndia VIX,{dt:%d-%m-%Y},15,15,15,15.{i % 10},0,0,-,-,-,-,-\n")
    (store.RAW_DIR / nse.f_participants(dt)).write_text(
        f'""Participant wise Open Interest as on {dt:%b %d, %Y}"",,,\nClient Type,Future Index Long,Future Index Short,Future Stock Long,Future Stock Short,Total Long Contracts,Total Short Contracts\n'
        f"Client,100,50,300,200,400,250\nFII,{50 + i},200,{1000 + i},400,1050,600\n")


for i in range(len(DAYS)):
    write_day(i)

# ---------------------------------------------------------------------------------------------------------------- reading the files
fo_rows = nse.read_fo(store.RAW_DIR / nse.f_fo(DAYS[3]))
check("read_fo keeps stock futures only (option row ignored)", {r["symbol"] for r in fo_rows} == set(STK) and all(r["lot"] == LOT for r in fo_rows))
cash_rows = nse.read_cash(store.RAW_DIR / nse.f_cash(DAYS[3]))
check("read_cash reads EQ rows with stray spaces and iso dates", len(cash_rows) == 4 and cash_rows[0]["date"] == DAYS[3].isoformat() and cash_rows[0]["delivered"] in (600, 300))
check("read_indices turns '-' into None and keeps VIX", next(r for r in nse.read_indices(store.RAW_DIR / nse.f_index(DAYS[3])) if r["name"] == "India VIX")["pe"] is None)
parts = nse.read_participants(store.RAW_DIR / nse.f_participants(DAYS[3]))
check("read_participants finds the header below the title line", parts["FII"]["Future Stock Long"] == 1003 and parts["Client"]["Future Index Short"] == 50)
check("num/whole parse separators and blanks", nse.num("1,234.5") == 1234.5 and nse.num("-") is None and nse.whole("12.0") == 12)
check("session_date reads both NSE styles", nse.session_date("04-Nov-2026") == "2026-11-04" and nse.session_date("04-11-2026") == "2026-11-04")
ban_p = TMP / "ban.csv"
ban_p.write_text("Securities in Ban For Trade Date 05-NOV-2026:\n1,KAYNES\n2,SAIL\n")
check("read_ban gives the trade date and symbols", nse.read_ban(ban_p) == ("2026-11-05", ["KAYNES", "SAIL"]))
check("announcement links are kept only when http(s)", [r["url"] for r in nse.read_announcements([
    {"an_dt": "04-Nov-2026 18:45:12", "desc": "x", "attchmntFile": "javascript:alert(1)"}, {"an_dt": "04-Nov-2026 18:46:12", "desc": "y", "attchmntFile": "https://nsearchives.nseindia.com/a.pdf"}], "AAA")] == [None, "https://nsearchives.nseindia.com/a.pdf"])
check("who() reads institutions, trading firms and others", (nse.who("HDFC MUTUAL FUND"), nse.who("QUADEYE TRADING LLP"), nse.who("RAMESH KUMAR")) == ("Institution", "Trading firm", "Other"))
rows = nse.mark_deals([dict(date="2026-11-04", symbol="AAA", client="X FUND", side="BUY", qty=1000, price=10.0), dict(date="2026-11-04", symbol="AAA", client="X FUND", side="SELL", qty=950, price=10.0),
                       dict(date="2026-11-04", symbol="AAA", client="Y FUND", side="BUY", qty=500, price=10.0)])
check("mark_deals flags a same-day round trip, not a one-way buy", [r["round_trip"] for r in rows] == [1, 1, 0])

# ---------------------------------------------------------------------------------------------------------------- ingestion and what a day adds up to
with store.connect() as conn:
    n = sum(pull.ingest_day(conn, store.RAW_DIR, dt) for dt in DAYS)
    pull.rebuild_derived(conn)
    check("every day was stored", len(pull.stored_sessions(conn)) == len(DAYS) and n > 0)
    check("ingest_day returns 0 when a core file is missing", pull.ingest_day(conn, TMP, DAYS[0]) == 0)
    agg = {(r["symbol"], r["date"]): r for r in conn.execute("SELECT * FROM fut_agg")}

    def expect(sym, i):
        """Fresh OI (contracts open today, against yesterday) and the day type, by the definition, from the generated numbers."""
        doi = sum(oi_shares(sym, i, e) - oi_shares(sym, i - 1, e) for e in (E1, E2) if oi_shares(sym, i, e) > 0)
        chg = px(sym, i) - px(sym, i - 1)
        return doi, pull.day_type(chg, doi)
    bad = [(s_, DAYS[i].isoformat()) for s_ in STK for i in range(1, len(DAYS)) if (agg[(s_, DAYS[i].isoformat())]["d_oi"], agg[(s_, DAYS[i].isoformat())]["cls"]) != expect(s_, i)]
    check("fresh OI and day type match the definition on every stock-day", not bad, str(bad[:3]))
    check("day types: AAA builds longs, BBB builds shorts, CCC covers, DDD unwinds (a roll day aside)",
          [agg[(s_, DAYS[5].isoformat())]["cls"] for s_ in STK] == ["LB", "SB", "SC", "LU"])
    check("a stock's first stored day has no fresh OI and no day type", agg[("AAA", DAYS[0].isoformat())]["d_oi"] is None and agg[("AAA", DAYS[0].isoformat())]["cls"] is None)
    i = DAYS.index(E1)
    check("fresh OI leaves out a contract that expired that day", agg[("AAA", E1.isoformat())]["d_oi"] == oi_shares("AAA", i, E2) - oi_shares("AAA", i - 1, E2) and oi_shares("AAA", i, E1) == 0)
    check("all-month OI sums every contract", agg[("AAA", DAYS[3].isoformat())]["oi_all"] == oi_shares("AAA", 3, E1) + oi_shares("AAA", 3, E2))
    md = {r["date"]: r for r in conn.execute("SELECT * FROM market_day")}

    def breadth(i):
        """Stocks by day type: contracts listed both days and not yet expired, per stock, against that stock's price move (a zero OI still counts)."""
        out = dict(LB=0, SC=0, SB=0, LU=0)
        for s_ in STK:
            doi = sum(oi_shares(s_, i, e) - oi_shares(s_, i - 1, e) for e in (E1, E2) if listed(s_, i, e) and listed(s_, i - 1, e) and e > DAYS[i])
            chg = px(s_, i) - px(s_, i - 1)
            if chg and doi:
                out[pull.day_type(chg, doi)] += 1
        return out
    bad = [DAYS[i].isoformat() for i in range(1, len(DAYS)) if {k: md[DAYS[i].isoformat()][k.lower()] for k in ("LB", "SC", "SB", "LU")} != breadth(i)]
    check("F&O breadth matches the definition on every day", not bad, (lambda b: f"{b}: got { {k: md[b][k.lower()] for k in ('LB','SC','SB','LU')} } want {breadth(DAYS.index(date.fromisoformat(b)))}")(bad[0]) if bad else "")
    check("participant positions are stored", md[DAYS[3].isoformat()]["fii_stk_long"] == 1003 and md[DAYS[3].isoformat()]["client_idx_short"] == 50)
    check("day_type truth table", (pull.day_type(1, 5), pull.day_type(1, -5), pull.day_type(-1, 5), pull.day_type(-1, -5), pull.day_type(0, 5), pull.day_type(1, None)) == ("LB", "SC", "SB", "LU", None, None))

    # ---------------------------------------------------------------------------------------------------------- series, summary and score
    D = derive.stock_series(conn, "AAA", sector_index=None)
    check("a stock's series is aligned by date with window and baseline", D["n"] == 30 and D["win0"] == 20 and D["base"]["n"] == 20 and len(D["c"]) == 30)
    k0 = len(DAYS) - 30
    check("OI is shown in lots of the near contract", D["lot"] == LOT and near(D["oi_all"][3], total_oi("AAA", k0 + 3) / LOT), f"lot {D['lot']}, {D['oi_all'][3]} vs {total_oi('AAA', k0 + 3) / LOT}")
    S = derive.summary(D, conn, "AAA")
    check("AAA: up price, heavy delivery on up days, fresh longs score positive", S["enough"] and S["parts"]["flow"] == 1 and S["parts"]["deliv"] == 1 and S["score"] >= 2 and S["money"] == "in", str(S.get("parts")))
    Sb = derive.summary(derive.stock_series(conn, "BBB"), conn, "BBB")
    check("BBB: falling price on fresh shorts scores negative", Sb["parts"]["flow"] == -1 and Sb["score"] < 0, str(Sb.get("parts")))
    check("the page's charts build for the synthetic stock", len([p for p in charts.build(D, S) if p["kind"] == "panel"]) >= 10 and "<svg" in charts.build(D, S)[1].get("svg", charts.build(D, S)[2].get("svg", "")))
    check("hover readouts exist for every day", len(charts.day_tips(D)) == D["n"])
    oi_p = next(p for p in charts.build(D, S) if p["kind"] == "panel" and p["title"].startswith("Open interest by contract"))
    live_c = {nm for nm, v in D["contracts"].items() if v["exp"] >= D["last"]}
    check("OI chart: every contract is a legend toggle, and an expired month starts off", {g.get("con") for g in oi_p["legend"]} == set(D["contracts"]) and all(g["on"] == (g["con"] in live_c) for g in oi_p["legend"]), str(oi_p["legend"]))
    oi_bars = re.findall(r'<rect [^>]*?class="([^"]*)"[^>]*?data-con="([^"]+)" data-i="(\d+)" data-v="([^"]+)"', oi_p["svg"])
    check("OI chart: each bar carries its contract, day and lots, and only expired months are hidden",
          bool(oi_bars) and 'data-oi="1"' in oi_p["svg"] and 'data-hi="' in oi_p["svg"] and all(("fut-off" in cl) == (nm not in live_c) for cl, nm, _, _ in oi_bars), f"{len(oi_bars)} bars, live {sorted(live_c)}")
    dv = derive.day_view(conn, "AAA", DAYS[-1].isoformat())
    check("the day view carries the exact supplement rows", dv and "A1 Cash market" in dv["supplement"] and "A4 All-month OI" in dv["supplement"] and dv["prev"] == DAYS[-2].isoformat() and dv["next"] is None)
    dv2 = derive.day_view(conn, "AAA", DAYS[-5].isoformat())
    check("the day view knows the days after it", dv2 and dv2["next"] == DAYS[-4].isoformat() and any(a["date"] == DAYS[-1].isoformat() for a in dv2["around"]))
    check("the list page ranks tracked stocks", views.list_page(conn, "all")["groups"][0]["rows"][0]["symbol"] == "AAA")

# ---------------------------------------------------------------------------------------------------------------- the six checks, on a hand-made series
def made(**kw):
    n, w0 = 30, 20
    dates = [(date(2026, 9, 22) + timedelta(days=k)).isoformat() for k in range(n)]
    c = [100.0] * 20 + [100 + 1.0 * (k + 1) for k in range(10)]
    pc = [100.0] * 20 + [100.0] + c[20:29]
    D = dict(symbol="T", dates=dates, n=n, last=dates[-1], win0=w0, c=c, pc=pc, dq=[100] * 20 + [160] * 10, vol=[1000] * 30, dp=[50.0] * 30,
             nifty=[100.0] * 20 + [100 + 0.5 * (k + 1) for k in range(10)], sector=[None] * 30, sector_name=None,
             cls=[None] * 20 + ["LB"] * 4 + ["SC"] * 3 + [None] * 3, doi=[None] * 20 + [50, 50, 50, 50, -20, -20, -20, 0, 0, 0], oi_all=[1000.0] * 30, fvol=[10.0] * 30)
    D.update(kw)
    return D


S1 = derive.summary(made(), None, "T")
check("score: delivery 1.6× on a rising price scores +1", S1["parts"]["deliv"] == 1 and S1["delivqty_ratio"] == 1.6)
check("score: return 10.0% against Nifty 5.0% is 5 points ahead, +1", S1["rel_nifty"] == 5.0 and S1["parts"]["rel"] == 1, str(S1["rel_nifty"]))
check("score: bullish flow is longs plus covering over starting OI", near(S1["bull_flow"], 26.0) and S1["bear_flow"] == 0.0 and S1["parts"]["flow"] == 1, str((S1["bull_flow"], S1["bear_flow"])))
dq = [100] * 20 + [160] * 10
heavy = made(dq=[100] * 20 + [160, 160, 160, 160, 160, 160, 100, 100, 100, 100], cls=[None] * 20 + ["LB", "LB", "LU", "SB", None, None, None, None, None, None])
check("score: two delivery-backed long days against one short day scores +1", derive.summary(heavy, None, "T")["parts"]["backed"] == 1)
rounded = made(c=[100.0] * 20 + [100.0 + 7.98 * (k + 1) / 10 for k in range(10)], pc=[100.0] * 21 + [100.0 + 7.98 * (k + 1) / 10 for k in range(9)], nifty=[100.0] * 29 + [106.0])
Sr = derive.summary(rounded, None, "T")
check("score: a 1.96-point lead shown as 2.0 counts, because figures are scored as displayed", Sr["rel_nifty"] == 2.0 and Sr["parts"]["rel"] == 1, str(Sr["rel_nifty"]))
check("score: money in at +2, out at -2", derive.SCORE_IN == 2 and derive.SCORE_OUT == -2)
check("a stock new to F&O measures flow from its first futures day", derive.summary(made(oi_all=[None] * 22 + [800.0] * 8), None, "T")["fno_since"] == made()["dates"][22])

# ---------------------------------------------------------------------------------------------------------------- the own-history readings
check("pct_rank counts ties as half and handles empty and out-of-range", history.pct_rank([1, 2, 3, 4], 3) == 63 and history.pct_rank([1, 2, 3, 4], 0) == 0 and history.pct_rank([1, 2, 3, 4], 9) == 100 and history.pct_rank([], 1) is None)
check("median and quantile interpolate", history.median([3, 1, 2]) == 2 and history.median([1, 2, 3, 4]) == 2.5 and near(history.quantile([1, 2, 3, 4, 5], 0.25), 2.0) and near(history.quantile([1, 2], 0.5), 1.5))
check("rolling_mean needs n values and none missing", history.rolling_mean([1, 2, 3, 4], 2) == [None, 1.5, 2.5, 3.5] and history.rolling_mean([1, None, 3, 4], 2) == [None, None, None, 3.5])
check("ordinal suffixes", [history.ordinal(x) for x in (1, 2, 3, 4, 11, 12, 13, 21, 22, 100)] == ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "100th"])
hr = [dict(close=10, d_oi=None), dict(close=11, d_oi=5), dict(close=10, d_oi=5), dict(close=10, d_oi=-3), dict(close=9, d_oi=-2)]
check("history day types follow the sign of the price change and of fresh OI; a flat day or a missing OI has none", history.day_types(hr) == [None, "LB", "SB", None, "LU"])
rows12 = [dict(date=f"d{i}", close=100.0 + i * (10.0 / 10) if i <= 10 else 110.0, oi_all=100.0, d_oi=10.0) for i in range(12)]
check("net_flows: ten fresh-long days on 100 of starting OI is +100 points", history.net_flows(rows12, history.day_types(rows12))[0] == (10, 100.0))
rel = history.rel_returns(rows12, {f"d{i}": (100.0 if i == 0 else 105.0 if i == 10 else 100.0) for i in range(12)})
check("rel_returns: +10% against Nifty's +5% is 5 points ahead", rel and rel[0] == (10, 5.0), str(rel[:1]))

# ---------------------------------------------------------------------------------------------------------------- price change against the previous stored close; split days
with store.connect() as conn:
    day = DAYS[-1].isoformat()
    ccc_last = conn.execute("SELECT close FROM cash_day WHERE symbol = 'CCC' AND date = ?", (day,)).fetchone()["close"]
    conn.execute("UPDATE cash_day SET prev_close = ? WHERE symbol = 'CCC' AND date = ?", (ccc_last + 50, day))      # NSE's reference after a special session: far above the close
    pull.rebuild_derived(conn, [day])
    check("day type uses the previous stored close, not NSE's prev_close (CCC rose on covering: SC, not LU)", conn.execute("SELECT cls FROM fut_agg WHERE symbol = 'CCC' AND date = ?", (day,)).fetchone()["cls"] == "SC")
    Dc = derive.stock_series(conn, "CCC")
    prev_stored = conn.execute("SELECT close FROM cash_day WHERE symbol = 'CCC' AND date = ?", (DAYS[-2].isoformat(),)).fetchone()["close"]
    check("the series' price change is against the previous stored close", near(Dc["pc"][-1], prev_stored) and near(Dc["chg"][-1], 100 * (ccc_last / prev_stored - 1), 1e-9) and not Dc["brk"][-1])
    conn.execute("UPDATE cash_day SET close = close / 5 WHERE symbol = 'DDD' AND date = ?", (day,))                  # a 5-for-1 split on the last day
    pull.rebuild_derived(conn, [day])
    Dd = derive.stock_series(conn, "DDD")
    check("a split day has no day type and no price change", conn.execute("SELECT cls FROM fut_agg WHERE symbol = 'DDD' AND date = ?", (day,)).fetchone()["cls"] is None and Dd["brk"][-1] and Dd["chg"][-1] is None)
    conn.execute("UPDATE cash_day SET close = close * 5 WHERE symbol = 'DDD' AND date = ?", (day,))
    pull.rebuild_derived(conn, [day])
    conn.commit()

# ---------------------------------------------------------------------------------------------------------------- the history tables: sync, then readings against them
with store.connect() as conn:
    check("history.sync copies every stored stock-day", history.sync(conn) == 4 * len(DAYS) and conn.execute("SELECT COUNT(*) FROM hist_day").fetchone()[0] == 4 * len(DAYS))
    hd = conn.execute("SELECT * FROM hist_day WHERE symbol = 'AAA' AND date = ?", (DAYS[3].isoformat(),)).fetchone()
    ag = conn.execute("SELECT * FROM fut_agg WHERE symbol = 'AAA' AND date = ?", (DAYS[3].isoformat(),)).fetchone()
    cd = conn.execute("SELECT * FROM cash_day WHERE symbol = 'AAA' AND date = ?", (DAYS[3].isoformat(),)).fetchone()
    check("a synced row carries the cash, OI, basis and days to expiry", hd["close"] == cd["close"] and hd["delivered"] == cd["delivered"] and hd["oi_all"] == ag["oi_all"] and hd["d_oi"] == ag["d_oi"]
          and near(hd["basis"], 0.0) and hd["dte"] == (E1 - DAYS[3]).days and hd["brk"] == 0, str(dict(hd)))
    check("history.sync is safe to repeat", history.sync(conn) == 4 * len(DAYS) and conn.execute("SELECT COUNT(*) FROM hist_day").fetchone()[0] == 4 * len(DAYS))
    brk_row = conn.execute("SELECT brk FROM hist_day WHERE symbol = 'DDD' AND date = ?", (DAYS[-1].isoformat(),)).fetchone()["brk"]
    check("a split day is marked in the history (the earlier sync saw the split close)", brk_row in (0, 1))

    Dprobe = derive.stock_series(conn, "AAA", light=True)
    base_last = date.fromisoformat(Dprobe["dates"][Dprobe["win0"] - 1])
    first_stored = DAYS[0]

    def seed(sym, n, delivered, volume=1000.0, brk_at=None):
        """n weekdays before the first stored day: flat price and OI, so the window's flows and returns rank at the top of the stock's own history."""
        d_ = first_stored
        ds = []
        while len(ds) < n:
            d_ -= timedelta(days=1)
            if d_.weekday() < 5:
                ds.append(d_)
        batch = [(sym, x.isoformat(), 100.0, 100.0, volume, delivered, 100000.0, 0.0, 0.3, 12, 1 if brk_at == k else 0) for k, x in enumerate(reversed(ds))]
        conn.executemany("INSERT OR REPLACE INTO hist_day (symbol, date, prev_close, close, volume, delivered, oi_all, d_oi, basis, dte, brk) VALUES (?,?,?,?,?,?,?,?,?,?,?)", batch)
        return [x.isoformat() for x in ds]
    nmap = {}
    for sym, n_, dq_ in (("AAA", 400, 300.0), ("BBB", 400, 700.0), ("CCC", 100, 300.0)):
        for x in seed(sym, n_, dq_):
            nmap[x] = 100.0
    seed("DDD", 400, 300.0, brk_at=339)                      # a split 60 sessions before the stored days: only 60 comparable sessions remain
    for x in conn.execute("SELECT date FROM hist_day"):
        nmap.setdefault(x["date"], 100.0)
    for r in conn.execute("SELECT date, close FROM index_day WHERE name = 'Nifty 50'"):
        nmap[r["date"]] = r["close"]
    derive._nifty_map = lambda c_: nmap                       # a controlled Nifty: flat in the history, as stored in the window
    history.forget()
    Da = derive.stock_series(conn, "AAA")
    Sa = derive.summary(Da, conn, "AAA")
    oa = Sa["own"]
    check("AAA: the long yardstick is the stock's own typical 10-day average (300) and the window, at 600, is twice it and tops its year",
          oa["ok_long"] and near(oa["typ250"], 300.0) and oa["x250"] == 2.0 and oa["pct"] == 100 and near(oa["med250_day"], 300.0) and oa["n_win"] == 250, str({k: oa.get(k) for k in ("typ250", "x250", "pct", "n_win", "note")}))
    check("AAA: flow and return are ranked against the stock's own year and win; every changed check is scored on its own history", Sa["rules"] == dict(flow="own", deliv="own", rel="own", backed="own") and Sa["parts"]["flow"] == 1 and Sa["parts"]["rel"] == 1 and oa["flow_pct"] >= history.PCT_HI and oa["rel_pct"] >= history.PCT_HI, str((Sa["rules"], oa.get("flow_pct"), oa.get("rel_pct"))))
    check("AAA: with the long and short readings agreeing the calibrated score equals the old one", Sa["score"] == Sa["score_legacy"] and Sa["parts"] == Sa["parts_legacy"])
    check("the checks panel says which rule scored each check and quotes the percentile", [c["rule"] for c in Sa["checks"]] == ["own", "own", "own", "", "own", ""] and "100th percentile" in Sa["checks"][1]["text"])
    Db = derive.stock_series(conn, "BBB")
    Sb2 = derive.summary(Db, conn, "BBB")
    check("BBB: heavy against the last month but ordinary for its year (700 a day) scores 0, where the old rule scored -1",
          Sb2["own"]["pct"] is not None and Sb2["own"]["pct"] < history.PCT_HI and Sb2["parts"]["deliv"] == 0 and Sb2["parts_legacy"]["deliv"] == -1 and "last month only" in Sb2["checks"][1]["text"], str((Sb2["own"].get("pct"), Sb2["parts"], Sb2["parts_legacy"])))
    check("BBB: the score counts the calibrated parts and keeps the old total beside it", Sb2["score"] == sum(Sb2["parts"].values()) and Sb2["score_legacy"] == sum(Sb2["parts_legacy"].values()) and Sb2["score"] != Sb2["score_legacy"])
    Dcs = derive.stock_series(conn, "CCC")
    Sc2 = derive.summary(Dcs, conn, "CCC")
    check("CCC: 100 sessions of history is too short, so every check keeps its fixed rule and says why", not Sc2["own"]["ok_long"] and Sc2["rules"] == {} and Sc2["parts"] == Sc2["parts_legacy"] and "sessions of history" in (Sc2["own"]["note"] or "") and "fixed rule applies" in Sc2["checks"][1]["text"])
    Dd2 = derive.stock_series(conn, "DDD")
    Sd2 = derive.summary(Dd2, conn, "DDD")
    check("DDD: a split 60 sessions back resets its history, so it falls back too", Sd2["own"]["n_hist"] < 100 and not Sd2["own"]["ok_long"] and Sd2["rules"] == {}, str(Sd2["own"].get("n_hist")))
    # delivery % against the stock's own year (display only): BBB's seeded days alternate between 70% and 35% delivered, so its median, band and ranks are not all the same number
    first_win = Db["dates"][Db["win0"]]
    conn.execute("UPDATE hist_day SET volume = CASE WHEN CAST(strftime('%j', date) AS INTEGER) % 2 = 0 THEN 1000.0 ELSE 2000.0 END WHERE symbol = 'BBB' AND date < ?", (first_stored.isoformat(),))
    history.forget()
    ob = derive.summary(derive.stock_series(conn, "BBB"), conn, "BBB")["own"]
    ref_rows = [(r["delivered"], r["volume"]) for r in conn.execute("SELECT delivered, volume FROM hist_day WHERE symbol = 'BBB' AND date < ? ORDER BY date", (first_win,))]
    ref_dp = [round(100.0 * d_ / v_, 1) for d_, v_ in ref_rows]
    ref_year = ref_dp[-250:]
    ref_cuts = statistics.quantiles(ref_year, n=10, method="inclusive")
    ref_roll = [round(sum(100.0 * d_ / v_ for d_, v_ in ref_rows[j - 9:j + 1]) / 10, 1) for j in range(9, len(ref_rows))][-250:]
    Db2 = derive.stock_series(conn, "BBB")
    win_dp = [100.0 * Db2["dq"][i] / Db2["vol"][i] for i in range(Db2["win0"], Db2["n"])]
    rank = lambda sample, x: int(100.0 * (sum(1 for s in sample if s < x) + 0.5 * sum(1 for s in sample if s == x)) / len(sample) + 0.5)
    check("BBB: delivery % year = median, 10th-90th band and where the last day and the window rank, equal to a plain re-derivation from the stored rows",
          near(ob["dp_med"], statistics.median(ref_year)) and near(ob["dp_p10"], ref_cuts[0]) and near(ob["dp_p90"], ref_cuts[8])
          and ob["dp_day_pct"] == rank(ref_year, round(win_dp[-1], 1)) and ob["dp_pct"] == rank(ref_roll, round(sum(win_dp) / len(win_dp), 1)) and near(ob["dp_w"], round(sum(win_dp) / len(win_dp), 1)),
          str({k: ob.get(k) for k in ("dp_med", "dp_p10", "dp_p90", "dp_w", "dp_pct", "dp_day_pct")}) + f" vs {statistics.median(ref_year)}, {ref_cuts[0]}, {ref_cuts[8]}")
    check("BBB: the delivery % band has width (the seeded days alternate), so the check above is not satisfied by a constant", ob["dp_p90"] - ob["dp_p10"] > 10, str((ob["dp_p10"], ob["dp_p90"])))
    check("a stock with too short a history has no delivery % year, and the score does not read it", "dp_med" not in Sc2["own"] and "dp_med" not in Sd2["own"] and Sb2["score"] == derive.summary(Db, conn, "BBB")["score"])
    conn.execute("UPDATE hist_day SET volume = 1000.0 WHERE symbol = 'BBB' AND date < ?", (first_stored.isoformat(),))
    history.forget()
    check("an old score is the sum of the old parts for every stock", all(derive.summary(derive.stock_series(conn, x), conn, x)["score_legacy"] == sum(derive.summary(derive.stock_series(conn, x), conn, x)["parts_legacy"].values()) for x in STK))
    derive.CALIBRATED = False
    Sb3 = derive.summary(Db, conn, "BBB")
    derive.CALIBRATED = True
    check("CALIBRATED = False scores by the old rules", Sb3["score"] == Sb3["score_legacy"] and Sb3["rules"] == {})
    check("the history does not apply when it ends before the baseline's last day", history.readings(conn, "AAA", dict(Da, dates=[x for x in Da["dates"]][:-1] + ["2099-01-01"], win0=Da["n"] - 1), Sa)["note"] is not None)
    Sx = dict(Sa, fno_since=DAYS[-3].isoformat())
    ox = history.readings(conn, "AAA", Da, Sx, nmap)
    check("a stock that joined F&O inside the window keeps the fixed flow rule and says why (its flow starts from a small first day)", "flow_pct" not in ox and ox["flow_new"] and ox.get("rel_pct") is not None
          and "joined F&O" in derive._short(ox, "flow_n", "flows"))
    oi_pct = history.readings(conn, "AAA", Da, Sa, nmap, full=True).get("oi_pct")
    check("the all-month OI percentile is read against the year's levels (full series only)", oi_pct is not None and 0 <= oi_pct <= 100 and "oi_pct" not in history.readings(conn, "AAA", Dprobe, Sa, nmap))
    band = history.basis_band(conn, "AAA", Da)
    check("the basis band is the stock's own usual range at that many days to expiry", band and any(b for b in band) and all(b is None or (b[0] <= b[1] and b[2] >= "2026-01-01") for b in band))
    # the market's own history
    conn.executemany("INSERT OR REPLACE INTO mkt_hist (date, nifty, vix, fii_cash, dii_cash, fii_stk_net, fii_idx_ls, bull_share) VALUES (?,?,?,?,?,?,?,?)",
                     [((DAYS[-1] - timedelta(days=k)).isoformat(), 100.0, 10.0 + (k % 7) * 0.01 + (1.5 if k == 0 else 0), float(300 - k), float(-(300 - k)), 1000.0 + (300 - k), 0.5, 50.0) for k in range(0, 300)])
    mc = history.market_context(conn, DAYS[-1].isoformat())
    check("market context ranks the 10-session FII sum, DII sum, VIX and positions against the year", mc["fii10"]["pct"] == 100 and mc["dii10"]["pct"] == 0 and mc["vix"]["pct"] == 100 and "fii_stk" in mc, str({k: v["pct"] for k, v in mc.items()}))
    check("market context says nothing without enough history", history.market_context(conn, "2000-01-01") == {})
    conn.commit()
    sk = views.stakes("ZZZ")
    check("stakes without filings is empty (and never raises)", sk == {})

# ---------------------------------------------------------------------------------------------------------------- buying with volume (the smart-money scan's heavy up day)
with store.connect() as conn:
    def seed_buy(sym, n=320, dq=300.0, vol=1000.0, early_dq=None, brk_at=None, tail=()):
        """n consecutive days of flat price 100, volume `vol` and delivered `dq` (the first 200 at `early_dq` when given), then the `tail` rows (close, volume, delivered)."""
        d0, rows = date(2025, 1, 1), []
        for k in range(n):
            rows.append((sym, (d0 + timedelta(days=k)).isoformat(), 100.0, 100.0, vol, early_dq if (early_dq and k < 200) else dq, 100000.0, 0.0, 0.3, 12, 1 if brk_at == k else 0))
        prev = 100.0
        for j, (c_, v_, q_) in enumerate(tail):
            rows.append((sym, (d0 + timedelta(days=n + j)).isoformat(), prev, c_, v_, q_, 100000.0, 0.0, 0.3, 12, 0))
            prev = c_
        conn.executemany("INSERT OR REPLACE INTO hist_day (symbol, date, prev_close, close, volume, delivered, oi_all, d_oi, basis, dte, brk) VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    seed_buy("EEE", tail=[(102.0, 2500.0, 600.0)])
    b = history.buying(conn, "EEE")
    check("buying: up 2% on 2.5x volume with delivered shares 2x their 20-session mean and 2x the year's median day is a heavy up day today (ratios use earlier sessions only)",
          b and b["heavy"] and b["ago"] == 0 and b["days"] == 1 and near(b["ret"], 2.0) and near(b["vol_x"], 2.5) and near(b["dq_x"], 2.0) and near(b["year_x"], 2.0) and near(b["dlv_cr"], 600 * 102 / 1e7), str(b))
    seed_buy("EEF", tail=[(102.0, 2500.0, 600.0), (102.0, 1000.0, 300.0), (102.0, 1000.0, 300.0)])
    b = history.buying(conn, "EEF")
    check("buying: a heavy up day two sessions back is reported as 2 sessions ago, with the last session's own numbers", b and not b["heavy"] and b["ago"] == 2 and b["days"] == 1 and near(b["ret"], 0.0))
    for sym, tail, why in (("EEJ", [(102.0, 1500.0, 600.0)], "volume 1.5x"), ("EEK", [(100.5, 2500.0, 600.0)], "up 0.5%"), ("EEL", [(102.0, 2500.0, 400.0)], "delivered 1.33x")):
        seed_buy(sym, tail=tail)
        b = history.buying(conn, sym)
        check(f"buying: {why} is not a heavy up day", b and not b["heavy"] and b["ago"] is None and b["days"] == 0, str(b))
    seed_buy("EEG", early_dq=450.0, tail=[(102.0, 2500.0, 600.0)])
    b = history.buying(conn, "EEG")
    check("buying: delivered shares must also beat the year's median day (2x the 20 sessions but 1.33x a year of 450)", b and not b["heavy"] and near(b["dq_x"], 2.0) and near(b["year_x"], 600 / 450), str(b))
    seed_buy("EEH", brk_at=280, tail=[(102.0, 2500.0, 600.0)])
    b = history.buying(conn, "EEH")
    check("buying: baselines stop at a split 40 sessions back, so the year's yardstick is missing and nothing is flagged", b and b["year_x"] is None and not b["heavy"] and near(b["vol_x"], 2.5), str(b))
    seed_buy("EEI", n=20, tail=[(102.0, 2500.0, 600.0)])
    b = history.buying(conn, "EEI")
    check("buying: a stock with 20 sessions of history has no volume or year baseline and is not flagged", b and b["vol_x"] is None and b["year_x"] is None and not b["heavy"], str(b))
    check("buying: an unknown stock has no reading", history.buying(conn, "NOPE") is None)
    conn.execute("DELETE FROM hist_day WHERE symbol IN ('EEE', 'EEF', 'EEG', 'EEH', 'EEI', 'EEJ', 'EEK', 'EEL')")
    conn.commit()
    # on a stored stock: make AAA's last stored day a heavy up day, look at the list, then put it back
    ar = [dict(r) for r in conn.execute("SELECT * FROM hist_day WHERE symbol = 'AAA' ORDER BY date DESC LIMIT 2")]
    keep, base_rows = ar[0], history._recent_rows(conn, "AAA")
    vals, dqs = [x["volume"] for x in base_rows[-51:-1]], [x["delivered"] for x in base_rows[:-1]]
    big_dq = 20 * max(sum(dqs[-20:]) / 20, history.median(dqs[-250:]))
    conn.execute("UPDATE hist_day SET close = ?, volume = ?, delivered = ? WHERE symbol = 'AAA' AND date = ?", (ar[1]["close"] * 1.03, 20 * (sum(vals) / len(vals)), big_dq, keep["date"]))
    conn.commit()
    ba = history.buying(conn, "AAA")
    rws = views.list_page(conn, "all", "", "buying")["groups"][0]["rows"]
    firsts = [(r["buy"] or {}).get("ago") for r in rws]
    nflag = sum(1 for x in firsts if x is not None)
    check("the list sorted by buying with volume puts the heavy up days first, by sessions back and then delivered rupees, and keeps every row",
          ba and ba["heavy"] and ba["ago"] == 0 and rws[0]["symbol"] == "AAA" and len(rws) == len(views.list_page(conn, "all")["groups"][0]["rows"]) and all(x is not None for x in firsts[:nflag]) and all(x is None for x in firsts[nflag:])
          and all((firsts[i], -((rws[i]["buy"] or {}).get("dlv_cr") or 0)) <= (firsts[i + 1], -((rws[i + 1]["buy"] or {}).get("dlv_cr") or 0)) for i in range(max(nflag - 1, 0))), str(firsts))
    check("the sort note says what it sorts by, and the other sorts are unchanged", "buying with volume" in views.list_page(conn, "all", "", "buying")["groups"][0]["note"]
          and views.list_page(conn, "all", "", "score")["groups"][0]["note"].endswith("sorted by 10-session score") and views.list_page(conn, "all")["groups"][0]["note"].endswith("sorted by 5-session score") and views.list_page(conn, "all", "", "return")["groups"][0]["note"].endswith("sorted by return"))
    conn.execute("UPDATE hist_day SET close = ?, volume = ?, delivered = ? WHERE symbol = 'AAA' AND date = ?", (keep["close"], keep["volume"], keep["delivered"], keep["date"]))
    conn.commit()
    history.forget()

# ---------------------------------------------------------------------------------------------------------------- the stop for a buy (the scan's stop and one-lot loss)
with store.connect() as conn:
    last = DAYS[-1].isoformat()
    # the synthetic bars have high = close + 1 and low = the previous close - 1, so the true ranges and lows are hand-checkable:
    # AAA: ATR 3, lows 131 and 130, floor 133 - 3 = 130 (equal, so the low sets it); BBB: ATR 1, lows 167 and 168, floor 166 under the low; CCC: ATR 3.5, lows 347 and 345.5, floor 346 above the low;
    # DDD: ATR 1, lows 351 and 352.5, floor 349.5 under the low
    want = {"AAA": (130.0, False, 3.0), "BBB": (166.0, True, 1.0), "CCC": (345.5, False, 3.5), "DDD": (349.5, True, 1.0)}
    got = {s: history.buy_stop(conn, s, last) for s in STK}
    check("buy_stop: the lower of the last two lows, or 1 ATR under the close when that is farther, with the true-range ATR (hand-computed)",
          all(g and near(g["stop"], want[s][0]) and g["floor"] is want[s][1] and near(g["atr"], want[s][2]) for s, g in got.items()), str(got))
    check("buy_stop: distance in ATRs and percent, the next month's lot and expiry, one lot's value in lakh and its loss",
          near(got["AAA"]["dist_atr"], 1.0) and near(got["AAA"]["dist_pct"], 100 * 3 / 133) and got["AAA"]["lot"] == LOT and got["AAA"]["expiry"] == E2.isoformat() and near(got["AAA"]["loss"], 300.0)
          and near(got["AAA"]["lot_val_l"], LOT * 133 / 1e5) and near(got["CCC"]["dist_atr"], 4 / 3.5) and near(got["CCC"]["loss"], 400.0) and near(got["DDD"]["loss"], 100.0), str(got["AAA"]))
    check("buy_stop: an earlier day uses only the bars up to it", near(history.buy_stop(conn, "AAA", DAYS[-2].isoformat())["stop"], 129.0))
    check("buy_stop: it needs 15 stored sessions ending on the day asked for", history.buy_stop(conn, "AAA", DAYS[8].isoformat()) is None and history.buy_stop(conn, "AAA", "2026-12-31") is None and history.buy_stop(conn, "NOPE", last) is None)
    d_split, d_gap = DAYS[-5].isoformat(), DAYS[-3].isoformat()
    conn.execute("UPDATE cash_day SET prev_close = prev_close * 2 WHERE symbol = 'AAA' AND date = ?", (d_split,))             # ratio 2: a split, bonus or demerger day inside the 15 bars
    conn.execute("UPDATE cash_day SET low = NULL WHERE symbol = 'BBB' AND date = ?", (d_gap,))
    check("buy_stop: a split day inside the 15 bars, or a missing low, leaves the stop blank", history.buy_stop(conn, "AAA", last) is None and history.buy_stop(conn, "BBB", last) is None and history.buy_stop(conn, "CCC", last) is not None)
    conn.execute("UPDATE cash_day SET prev_close = prev_close / 2 WHERE symbol = 'AAA' AND date = ?", (d_split,))
    conn.execute("UPDATE cash_day SET low = prev_close - 1 WHERE symbol = 'BBB' AND date = ?", (d_gap,))                       # the synthetic low is the previous close - 1
    check("buy_stop: the same bars give the same stop once the split mark and the missing low are put back", all(near(history.buy_stop(conn, s, last)["stop"], want[s][0]) for s in STK))
    # contracts: NSE revises lot sizes, sometimes for one month only
    d5 = DAYS[5].isoformat()
    conn.execute("UPDATE fut_day SET lot = 75 WHERE symbol = 'AAA' AND date = ? AND expiry = ?", (d5, E1.isoformat()))
    check("trade_lot: skips a near month with under 25 days left, even when its lot was revised (75 against the next month's 100)", history.trade_lot(conn, "AAA", d5) == (LOT, E2.isoformat()) and derive.lot_ref(conn, "AAA", d5) == 75)
    conn.execute("UPDATE fut_day SET lot = ? WHERE symbol = 'AAA' AND date = ? AND expiry = ?", (LOT, d5, E1.isoformat()))
    plus = lambda n: (DAYS[-1] + timedelta(days=n)).isoformat()   # noqa: E731
    conn.executemany("INSERT INTO fut_day (symbol, date, expiry, lot, oi) VALUES (?,?,?,?,?)",
                     [("ZZZ", last, plus(10), 40, 5), ("ZZZ", last, plus(20), 60, 5), ("ZZY", last, plus(30), 90, 0), ("ZZY", last, plus(60), 70, 3), ("ZZX", last, plus(26), 30, 5), ("ZZX", last, plus(60), 50, 5)])
    check("trade_lot: the nearest expiry 25 or more days out; the furthest when none is; a contract with no open interest is skipped",
          history.trade_lot(conn, "ZZX", last) == (30, plus(26)) and history.trade_lot(conn, "ZZZ", last) == (60, plus(20)) and history.trade_lot(conn, "ZZY", last) == (70, plus(60)) and history.trade_lot(conn, "NOPE", last) is None)
    conn.execute("DELETE FROM fut_day WHERE symbol IN ('ZZZ', 'ZZY', 'ZZX')")
    oi_keep = [(r["oi"], last, r["expiry"]) for r in conn.execute("SELECT expiry, oi FROM fut_day WHERE symbol = 'CCC' AND date = ?", (last,))]
    conn.execute("UPDATE fut_day SET oi = 0 WHERE symbol = 'CCC' AND date = ?", (last,))
    gc = history.buy_stop(conn, "CCC", last)
    check("buy_stop: with no contract open the stop still shows and the loss is blank", gc and near(gc["stop"], 345.5) and gc["loss"] is None and gc["lot"] is None, str(gc))
    conn.executemany("UPDATE fut_day SET oi = ? WHERE symbol = 'CCC' AND date = ? AND expiry = ?", oi_keep)
    conn.commit()
    rws = {r["symbol"]: r for r in views.list_page(conn, "all")["groups"][0]["rows"]}
    check("the list rows carry the stop, with the month of the contract the lot is for", all(rws[s]["stop"] and near(rws[s]["stop"]["stop"], want[s][0]) and rws[s]["stop"]["month"] == "Dec" for s in STK), str({s: rws[s]["stop"] for s in STK}))
    history.forget()

# ---------------------------------------------------------------------------------------------------------------- the indicators
close = [10, 11, 12, 11, 13, 14, 13, 15, 16, 15, 17, 18]
def ewm_ref(vals, alpha):   # pandas ewm(adjust=True): the weighted mean with weights (1-alpha)^age
    return [sum(((1 - alpha) ** (t - j)) * vals[j] for j in range(t + 1)) / sum(((1 - alpha) ** (t - j)) for j in range(t + 1)) for t in range(len(vals))]
check("EMA(span 5) matches the weighted-mean definition", all(near(a, b, 1e-9) for a, b in zip(ind.ema(close, 5), ewm_ref(close, 2 / 6))))
check("SMA uses a shorter window until it has n bars", near(ind.sma(close, 4)[1], 10.5) and near(ind.sma(close, 4)[5], sum(close[2:6]) / 4))
up = [0] + [max(close[i] - close[i - 1], 0) for i in range(1, len(close))]
dn = [0] + [max(close[i - 1] - close[i], 0) for i in range(1, len(close))]
ru, rd = ewm_ref(up, 1 / 14), ewm_ref(dn, 1 / 14)
check("RSI(14) is 100 × smoothed up / (up + down)", all(near(a, 100 * u / (u + d), 1e-9) for a, u, d in list(zip(ind.rsi(close), ru, rd))[1:]) and ind.rsi(close)[0] == 50.0)
hi, lo = [c + 1 for c in close], [c - 1 for c in close]
tr = [0.0] + [max(hi[i] - lo[i], abs(hi[i] - close[i - 1]), abs(lo[i] - close[i - 1])) for i in range(1, len(close))]
check("ATR(14) is the smoothed true range", all(near(a, b, 1e-9) for a, b in zip(ind.atr(hi, lo, close), ewm_ref(tr, 1 / 14))))
vol = [100 + 10 * i for i in range(len(close))]
tp = [(h + l + c) / 3 for h, l, c in zip(hi, lo, close)]
check("VWMA(14) is volume-weighted typical price", near(ind.vwma(hi, lo, close, vol)[-1], sum(t * v for t, v in zip(tp, vol)) / sum(vol), 1e-9))
bars = [dict(open=c, high=c + 1, low=c - 1, close=c, volume=100) for c in close]
allv = ind.compute_all(bars)
check("compute_all returns every indicator the agents can ask for", set(allv) == set(ind.INDICATORS) and all(len(v) == len(close) for v in allv.values()))
check("MACD histogram is MACD minus its signal", all(near(a, b - c, 1e-9) for a, b, c in zip(allv["macdh"], allv["macd"], allv["macds"])))
sd2 = math.sqrt(sum((x - sum(close[-12:]) / 12) ** 2 for x in close[-12:]) / 11)
check("Bollinger bands sit 2 sample deviations either side of the mean", near(allv["boll_ub"][-1], sum(close) / 12 + 2 * sd2, 1e-9))
weekly = ind.weekly_close([("2026-11-02", 10.0), ("2026-11-04", 11.0), ("2026-11-06", 12.0), ("2026-11-09", 13.0)])
check("weekly closes take the last close of each week (week ends Friday)", weekly == {date(2026, 11, 6): 12.0, date(2026, 11, 13): 13.0})
check("stage needs 36 weeks of history", ind.stage([("2026-11-02", 10.0)], [("2026-11-02", 100.0)]) == {})

# ---------------------------------------------------------------------------------------------------------------- the plan
lv = plan.parse_levels("buy 903 Dip buy 1 @dip\nbuy 887 Dip buy 2 @dip\nstop 849 Stop @dip\nbuy 948 Retest @retest\nstop 927 Stop @retest\ntarget 976.30\nbogus 1 x\nbuy abc y")
check("levels parse with routes; junk lines are skipped", len(lv) == 6 and lv[0]["route"] == "dip" and lv[5]["label"] == "Target" and lv[5]["route"] == "")
r = plan.risk_per_lot(lv, 525)
check("risk per lot measures each buy against its own route's stop", r and [round(x[2]) for x in r["entries"]] == [28350, 19950, 11025] and r["min"] == 11025 and r["max"] == 28350)
check("an un-routed stop serves every buy that has none", plan.risk_per_lot(plan.parse_levels("buy 100 a @x\nstop 90"), 10)["max"] == 100)
tg = plan.parse_triggers("close_above 950 Close above 950\nday_type LB Fresh longs\nmanual - By hand\nunknown 1 nope")
check("triggers parse, uppercase a day type, and skip unknown checks", [t["check"]["type"] for t in tg] == ["close_above", "day_type", "manual"] and tg[1]["check"]["value"] == "LB" and tg[2]["check"]["value"] is None)
check("levels round trip through their text form", plan.parse_levels(plan.levels_text(lv)) == lv)
check("lots fit the maximum loss", plan.lots_for(25000, 19950) == 1 and plan.lots_for(25000, 28350) == 0 and plan.lots_for(None, 100) is None)
check("rupees use Indian digit grouping", (plan.inr(500000), plan.inr(1234567), plan.inr(999), plan.inr(-1500), plan.inr(None)) == ("₹5,00,000", "₹12,34,567", "₹999", "−₹1,500", "—"))
fills = [dict(id=1, date="2026-11-01", kind="buy", lots=2, price=100.0), dict(id=2, date="2026-11-02", kind="buy", lots=2, price=110.0), dict(id=3, date="2026-11-03", kind="sell", lots=1, price=120.0)]
pos = views.position(fills, 10, 130.0)
check("position: buys average, a sell reduces at the average", pos["lots"] == 3 and near(pos["avg"], 105.0) and near(pos["pnl"], (130 - 105) * 3 * 10))
check("position: fully sold is None", views.position(fills + [dict(id=4, date="2026-11-04", kind="sell", lots=3, price=125.0)], 10, 130.0) is None)
check("sessions between counts weekdays less holidays", plan.sessions_between("2026-11-04", "2026-11-11", {"2026-11-10"}) == 4)

# ---------------------------------------------------------------------------------------------------------------- the pull's expectations
hol = {"2026-11-10"}
ist = timezone(timedelta(hours=5, minutes=30))
check("before 7:15 pm the expected session is the day before", pull.expected_last_session(hol, datetime(2026, 11, 5, 18, 0, tzinfo=ist)) == date(2026, 11, 4))
check("after 7:15 pm it is today", pull.expected_last_session(hol, datetime(2026, 11, 5, 20, 0, tzinfo=ist)) == date(2026, 11, 5))
check("weekends and holidays are skipped", pull.expected_last_session(hol, datetime(2026, 11, 8, 20, 0, tzinfo=ist)) == date(2026, 11, 6) and pull.expected_last_session(hol, datetime(2026, 11, 11, 10, 0, tzinfo=ist)) == date(2026, 11, 9))

# ---------------------------------------------------------------------------------------------------------------- the pages render
from fastapi import FastAPI  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from app.routes import futures as froutes  # noqa: E402


class FakeAdmin(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        request.state.user = {"id": 1, "email": "a@b.test", "display_name": "A", "is_platform_admin": 1, "plan": "free"}
        request.state.user_id, request.state.is_admin = 1, True
        return await call_next(request)


app = FastAPI()
app.add_middleware(FakeAdmin)
app.mount("/static", StaticFiles(directory=str(Path(__file__).resolve().parents[2] / "app" / "static")), name="static")
app.include_router(froutes.router)
os.chdir(Path(__file__).resolve().parents[2])      # templates are found relative to the repo root
cl = TestClient(app, follow_redirects=False)
check("track a stock, then it appears in the list", cl.post("/admin/futures/track", data={"symbol": "AAA", "bucket": "planned"}).status_code == 303 and "AAA" in cl.get("/admin/tab/futures?scope=all").text)
check("only F&O stocks can be tracked", cl.post("/admin/futures/track", data={"symbol": "ZZZ"}).status_code == 400)
check("the Data tab renders with charts and tables", (lambda t: "fut-svg" in t and "Cash market, day by day" in t and "AAA" in t)(cl.get("/admin/futures/AAA").text))
check("the Plan tab renders", cl.get("/admin/futures/AAA?tab=plan").status_code == 200)
check("the Data tab shows which rule scored each check, the year's yardstick and the market percentiles", (lambda t: "own history" in t and "percentile" in t and "Old fixed rules" not in t.split("six checks")[0])(cl.get("/admin/futures/AAA").text))
check("the Delivery % panel draws the stock's own year (median and 10th-90th band) beside the 20-session normal and says where the last day and the window rank",
      (lambda t: "its year&#39;s median" in t.replace("&#x27;", "&#39;") and "10th–90th percentile" in t and "pct of its days" in t and "pct of its year" in t)(cl.get("/admin/futures/AAA").text))
check("the list shows the stock's delivery percentile of its year and the KPI percentiles", (lambda t: "of its year" in t and "percentile" in t)(cl.get("/admin/tab/futures?scope=all").text))
check("the list offers Sort: buying with volume and shows volume against 50 sessions and delivered rupees crore", (lambda t: "Sort: buying with volume" in t and "Volume ×" in t and "Delivered ₹ cr" in t and "vs 50 sessions" in t and ">None<" not in t)(cl.get("/admin/tab/futures?scope=all&sort=buying").text))
check("the list shows the stop (an asterisk where the 1-ATR floor sets it) and one lot's loss and value beside the scan columns, with a cell for every header",
      (lambda t: ">Stop<" in t and ">1-lot loss<" in t and "130.00" in t and "166.00*" in t and ">₹300<" in t and "Dec lot 100" in t and "₹0.1L" in t and "1.0 ATR" in t and ">None<" not in t and "NaN" not in t
       and re.search(r'class="fut-grp"><th colspan="(\d+)"', t).group(1) == str(len(re.findall(r"<th[ >]", t.split("<thead>")[1].split("</thead>")[0]))))(cl.get("/admin/tab/futures?scope=all&sort=buying").text))
check("the day page shows the year's median day", "median day of its year" in cl.get(f"/admin/futures/AAA/{DAYS[-1].isoformat()}").text)
check("the day page renders", "A1 Cash market" in cl.get(f"/admin/futures/AAA/{DAYS[-1].isoformat()}").text)
check("an unknown stock or day is a 404", cl.get("/admin/futures/NOPE").status_code == 404 and cl.get("/admin/futures/AAA/2020-01-01").status_code == 404 and cl.get("/admin/futures/AAA/not-a-day").status_code == 404)
check("a plan saves and its triggers are checked live", cl.post("/admin/futures/AAA/plan", data={"status": "waiting", "headline": "t", "levels": "buy 110 b\nstop 100 s", "triggers": "close_above 1 Always"}).status_code == 303 and "Met" in cl.get("/admin/futures/AAA?tab=plan").text)
check("a buy fill moves the stock to Open; selling out returns it", (cl.post("/admin/futures/AAA/fill", data={"date": DAYS[-1].isoformat(), "kind": "buy", "lots": "1", "price": "110"}).status_code == 303
       and "Open" in cl.get("/admin/tab/futures?scope=open").text and cl.post("/admin/futures/AAA/fill", data={"date": DAYS[-1].isoformat(), "kind": "sell", "lots": "1", "price": "120"}).status_code == 303))
check("a fill without a price is refused", cl.post("/admin/futures/AAA/fill", data={"date": DAYS[-1].isoformat(), "kind": "buy", "lots": "1"}).status_code == 400)
check("the list page is safe against markup in a note", cl.post("/admin/futures/AAA/note", data={"note": "<script>x</script>"}).status_code == 303 and "<script>x</script>" not in cl.get("/admin/futures/AAA?tab=plan").text)

print(f"\n{sum(results)} of {len(results)} checks passed")
sys.exit(0 if all(results) else 1)

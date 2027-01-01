"""Sector money flow: what the templates need beyond the numbers (sector_calc.build): the status line, the rotation chart and the small drawings."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from app.futures import derive, sector_calc, store

TESTS_FILE = Path.home() / "fno-agents" / "screens" / "2026-12-31_sector" / "results.json"


def short(name: str) -> str:
    n = re.sub(r"^Nifty (India )?", "", name)
    for a, b in (("Fast Moving Consumer Goods", "FMCG"), ("Automobile and Auto Components", "Auto"), ("Information Technology", "IT"),
                 ("Oil Gas & Consumable Fuels", "Oil & Gas"), ("Media Entertainment & Publication", "Media"), ("Financial Services Ex-Bank", "Fin ex-Bank"),
                 ("Financial Services", "Financials"), ("Consumer Durables", "Durables"), ("Consumer Services", "Cons. Services"),
                 ("Construction Materials", "Cement etc."), ("Telecommunications", "Telecom"), ("Telecommunication", "Telecom"),
                 ("Healthcare Index", "Healthcare"), ("EV & New Age Automotive", "EV"), ("Capital Markets", "Cap. Markets"), ("Metals & Mining", "Metals")):
        n = n.replace(a, b)
    return n


def heat(x, step: float = 1.5) -> str:
    """A background class for an excess return: three strengths each way."""
    if x is None:
        return ""
    k = min(3, int(abs(x) / step) + (1 if abs(x) >= step / 3 else 0))
    return "" if k == 0 else f"h-{'p' if x > 0 else 'n'}{k}"


def spark(vals: list[float], w: int = 84, h: int = 22) -> str:
    if len(vals) < 5:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    pts = " ".join(f"{i * w / (len(vals) - 1):.1f},{h - 2 - (v - lo) / span * (h - 4):.1f}" for i, v in enumerate(vals))
    base = h - 2 - (100 - lo) / span * (h - 4)
    line = f'<line x1="0" x2="{w}" y1="{base:.1f}" y2="{base:.1f}" class="sec-sp0"/>' if lo < 100 < hi else ""
    return (f'<svg class="sec-spark {"up" if vals[-1] >= vals[0] else "dn"}" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
            f'aria-label="Sector against the Nifty 500, last 63 sessions">{line}<polyline points="{pts}"/></svg>')


def rotation_svg(rows: list[dict], which: str = "rot_d", w: int = 720, h: int = 430) -> str:
    """Level across, change up. Each sector is a trail ending in a dot; the four corners are the usual names."""
    pts = [(r, r[which]) for r in rows if r.get(which)]
    if not pts:
        return '<p class="fut-mut">Not enough history for this chart yet.</p>'
    dx = max(max(abs(p[0] - 100) for _, t in pts for p in t["trail"]), 1.0) * 1.12
    dy = max(max(abs(p[1] - 100) for _, t in pts for p in t["trail"]), 0.6) * 1.15
    L, R, T, B = 44, 14, 14, 30
    X = lambda v: L + (v - (100 - dx)) / (2 * dx) * (w - L - R)  # noqa: E731
    Y = lambda v: T + ((100 + dy) - v) / (2 * dy) * (h - T - B)  # noqa: E731
    cx, cy = X(100), Y(100)
    o = [f'<svg class="sec-rot" viewBox="0 0 {w} {h}" role="img" aria-label="Sector rotation: level against change">',
         f'<rect x="{cx}" y="{T}" width="{w - R - cx}" height="{cy - T}" class="q-lead"/><rect x="{cx}" y="{cy}" width="{w - R - cx}" height="{h - B - cy}" class="q-weak"/>',
         f'<rect x="{L}" y="{cy}" width="{cx - L}" height="{h - B - cy}" class="q-lag"/><rect x="{L}" y="{T}" width="{cx - L}" height="{cy - T}" class="q-imp"/>',
         f'<line x1="{L}" x2="{w - R}" y1="{cy}" y2="{cy}" class="ax"/><line x1="{cx}" x2="{cx}" y1="{T}" y2="{h - B}" class="ax"/>',
         f'<text x="{w - R - 6}" y="{T + 14}" class="ql" text-anchor="end">Leading</text><text x="{w - R - 6}" y="{h - B - 6}" class="ql" text-anchor="end">Weakening</text>',
         f'<text x="{L + 6}" y="{h - B - 6}" class="ql">Lagging</text><text x="{L + 6}" y="{T + 14}" class="ql">Improving</text>',
         f'<text x="{(L + w - R) / 2}" y="{h - 8}" class="axl" text-anchor="middle">Level against the Nifty 500 (100 = in line with its own average) →</text>',
         f'<text x="12" y="{(T + h - B) / 2}" class="axl" text-anchor="middle" transform="rotate(-90 12 {(T + h - B) / 2})">Change in level →</text>']
    for v in (100 - dx / 1.12, 100 + dx / 1.12):
        o.append(f'<text x="{X(v):.1f}" y="{h - B + 12}" class="tk" text-anchor="middle">{v:.1f}</text>')
    for v in (100 - dy / 1.15, 100 + dy / 1.15):
        o.append(f'<text x="{L - 4}" y="{Y(v) + 3:.1f}" class="tk" text-anchor="end">{v:.1f}</text>')
    for r, t in pts:
        q = t["quad"].lower()[:4]
        line = " ".join(f"{X(a):.1f},{Y(b):.1f}" for a, b in t["trail"])
        ex, ey = X(t["x"]), Y(t["y"])
        anchor, off = ("end", -7) if ex > w - 110 else ("start", 7)
        o.append(f'<g class="pt q-{q}" data-key="{r["key"]}"><title>{html.escape(r["name"])}: level {t["x"]}, change {t["y"]} ({t["quad"]})</title>'
                 f'<polyline points="{line}"/><circle cx="{ex:.1f}" cy="{ey:.1f}" r="4.2"/>'
                 f'<text x="{ex + off:.1f}" y="{ey + 3.5:.1f}" text-anchor="{anchor}">{html.escape(short(r["name"]))}</text></g>')
    o.append("</svg>")
    return "".join(o)


def flow_bar(f: dict | None) -> str:
    """Four segments either side of a centre line: fresh longs and short covering to the right, fresh shorts and long unwinding to the left."""
    if not f or f.get("lb_pct") is None:
        return ""
    scale = max(f["lb_pct"] + f["sc_pct"], f["sb_pct"] + f["lu_pct"], 4.0)
    wd = lambda v: f"{max(0.0, v) / scale * 50:.1f}"  # noqa: E731
    return (f'<span class="sec-fb" title="Fresh longs {f["lb_pct"]}%, short covering {f["sc_pct"]}%, fresh shorts {f["sb_pct"]}%, long unwinding {f["lu_pct"]}% of starting open interest">'
            f'<span class="l"><i class="lu" style="width:{wd(f["lu_pct"])}%"></i><i class="sb" style="width:{wd(f["sb_pct"])}%"></i></span>'
            f'<span class="r"><i class="lb" style="width:{wd(f["lb_pct"])}%"></i><i class="sc" style="width:{wd(f["sc_pct"])}%"></i></span></span>')


def bars(vals: list, w: int = 96, h: int = 24) -> str:
    """Signed bars, oldest first (the FPI fortnights)."""
    vals = [v or 0 for v in vals]
    if not vals:
        return ""
    m = max(abs(v) for v in vals) or 1.0
    bw = w / len(vals)
    o = [f'<svg class="sec-bars" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="Net FPI investment, last {len(vals)} fortnights">',
         f'<line x1="0" x2="{w}" y1="{h / 2}" y2="{h / 2}" class="sec-sp0"/>']
    for i, v in enumerate(vals):
        bh = abs(v) / m * (h / 2 - 1)
        o.append(f'<rect class="{"up" if v >= 0 else "dn"}" x="{i * bw + 1:.1f}" y="{h / 2 - bh if v >= 0 else h / 2:.1f}" width="{bw - 2:.1f}" height="{max(bh, 0.6):.1f}"/>')
    return "".join(o) + "</svg>"


def status(conn, v: dict) -> dict:
    g = lambda k: store.get_meta(conn, k)  # noqa: E731
    f = v.get("fpi") or {}
    log = [dict(r) for r in conn.execute("SELECT index_name, symbol, date, change FROM member_log ORDER BY date DESC, index_name LIMIT 12")]
    return dict(last=v.get("last"), last_label=derive.d_label(v["last"]) if v.get("last") else None, score_date=v.get("score_date"),
                fpi_period=f.get("period"), fpi_published=f.get("published"), fpi_n=f.get("n"), map_at=(g("sector_map_at") or "")[:10],
                weights_ok=g("sector_weights_ok") == "1", hist_at=(g("sector_index_hist_at") or "")[:10], log=log,
                n_stocks=v.get("n_stocks"), first=v.get("first"), sessions=v.get("sessions"))


def tests() -> dict | None:
    """The back-test figures (~/fno-agents/screens/2026-12-31_sector), shown as they were last run."""
    try:
        return json.loads(TESTS_FILE.read_text())
    except (OSError, ValueError):
        return None


def page(conn, grid: str = "industry", speed: str = "fut", sort: str = "") -> dict:
    v = sector_calc.build(conn)
    if v.get("empty"):
        return dict(empty=True)
    rows = v["industries"] if grid != "index" else v["indices"]
    rows = sorted(rows, key=lambda r: (r["rank"].get("m6" if speed == "cash" else "m1") or 999))
    return dict(v, grid="index" if grid == "index" else "industry", speed="cash" if speed == "cash" else "fut", board=rows, status=status(conn, v),
                rot_d=rotation_svg(rows, "rot_d"), rot_w=rotation_svg(rows, "rot_w"), tests=tests())


def detail(conn, key: str) -> dict | None:
    v = sector_calc.build(conn)
    r = (v.get("by_key") or {}).get(key)
    if not r:
        return None
    others = []          # the other groups these members sit in: an index's home industries, or the indices that cut across an industry
    syms = {m["symbol"] for m in r["members"]}
    for o in v["rows"]:
        if o["key"] != key and o["kind"] != r["kind"]:
            n = len(syms & {m["symbol"] for m in o["members"]})
            if n >= max(2, len(o["members"]) // 2 if r["kind"] == "industry" else 2):
                others.append(dict(key=o["key"], name=o["name"], n=n, of=o["n"], rs=o["rs"]["m1"], rank=o["rank"].get("m1"), tot=o["of"]))
    others.sort(key=lambda o: -o["n"])
    log = [dict(x) for x in conn.execute("SELECT symbol, date, change FROM member_log WHERE index_name = ? ORDER BY date DESC LIMIT 10", (r["name"],))]
    fpi_hist = []
    if r["kind"] == "industry" and r.get("fpi"):
        fpi_hist = [dict(x) for x in conn.execute("SELECT period_end, published, equity_net, equity_auc FROM fpi_sector WHERE sector = ? ORDER BY period_end DESC LIMIT 12",
                                                 (r["fpi"]["sector"],))]
    return dict(r=r, last=v["last"], others=others[:8], log=log, fpi_hist=fpi_hist, fpi=v.get("fpi") or {}, bench=v["bench"])

"""The Data tab's charts: one panel per series the agents read, drawn as inline SVG on a shared date axis, like app/viz.py (no chart library, no client
script for the drawing; colours come from the app's theme variables through the classes in futures.css, so light and dark both work).

Every panel shows the same sessions in the same columns, so a column can be read straight down the page. The last WINDOW sessions are shaded: the
window the agents read; the sessions before it are their baseline for what is normal. build(D, S) returns the page's list of panels and group headings.
"""
import math
from datetime import date
from html import escape

from app.futures import history
from app.futures.derive import WINDOW, d_short, mean, pct, sg

VW, L, R = 1100, 62, 200          # viewBox width; left margin for the value axis; right margin for the notes beside each panel
PW = VW - L - R
BW = 15                            # a bar's width in viewBox units
DOW = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def f1(x: float) -> str:
    return f"{x:.1f}"


def grp(n: float) -> str:
    return f"{n:,.0f}"


def g2(n: float) -> str:
    return f"{n:,.2f}"


def sgi(n: float) -> str:
    return ("+" if n > 0 else "−" if n < 0 else "") + f"{abs(n):,.0f}"


# ------------------------------------------------------------------------------------------------------------------------ scales and ticks
def nice_ticks(lo: float, hi: float, target: int = 4) -> list[float]:
    span = hi - lo
    if span <= 0:
        return [lo]
    raw = span / target
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if raw <= m * mag * 1.0001)
    start = math.ceil(lo / step - 1e-9) * step
    out, v = [], start
    while v <= hi + 1e-9:
        out.append(round(v, 10))
        v += step
    return out


def domain(vals: list, include: tuple = (), pad: float = 0.07) -> tuple[float, float]:
    v = [x for x in vals if x is not None] + list(include)
    lo, hi = min(v), max(v)
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    span = hi - lo
    return lo - span * pad, hi + span * pad


class Panel:
    """A drawing surface of one panel: primitives are appended in paint order and rendered as one <svg>."""

    def __init__(self, n: int, h: int, title: str = "", sub: str = "", read: str = "", legend: list | None = None, label: str = ""):
        self.n, self.h = n, h
        self.title, self.sub, self.read, self.legend = title, sub, read, legend or []
        self.label = label or f"{title}: {sub}"
        self.slot = PW / n
        self.out: list[str] = []
        self.data_attrs: dict = {}        # extra data-* attributes on the <svg>, for a panel that futures.js redraws

    # geometry
    def X(self, i: float) -> float:
        return L + self.slot * (i + 0.5)

    def rect(self, x, y, w, h, cls="", op=1.0, stroke="", dash="", attrs="", off=False):
        s = f' stroke-dasharray="{dash}"' if dash else ""
        st = f" s-{stroke}" if stroke else ""
        sw = ' stroke-width="1.1"' if stroke else ""
        if cls.startswith("hatch-"):      # a pattern fill (defined once on the page): texture, not colour, tells closing positions from fresh ones
            self.out.append(f'<rect x="{f1(x)}" y="{f1(y)}" width="{f1(w)}" height="{f1(max(h, 0.6))}" rx="1.5" fill="url(#fut-{cls})" class="{st.strip()}"{sw}{s}/>')
            return
        self.out.append(f'<rect x="{f1(x)}" y="{f1(y)}" width="{f1(w)}" height="{f1(max(h, 0.6))}" rx="1.5" class="f-{cls or "none"}{st}{" fut-off" if off else ""}" fill-opacity="{op}"{sw}{s}{attrs}/>')

    def line(self, x1, y1, x2, y2, cls="ink", sw=1.2, dash=""):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.out.append(f'<line x1="{f1(x1)}" y1="{f1(y1)}" x2="{f1(x2)}" y2="{f1(y2)}" class="s-{cls}" stroke-width="{sw}"{d}/>')

    def poly(self, pts, cls="ink", sw=1.6, dash=""):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.out.append(f'<polyline points="{" ".join(f"{f1(x)},{f1(y)}" for x, y in pts)}" class="s-{cls}" fill="none" stroke-width="{sw}" stroke-linejoin="round" stroke-linecap="round"{d}/>')

    def dot(self, x, y, r=2.4, cls="ink", hollow=False):
        self.out.append(f'<circle cx="{f1(x)}" cy="{f1(y)}" r="{r}" class="{"s-" + cls + " f-none" if hollow else "f-" + cls}" stroke-width="1.3"/>')

    def text(self, x, y, s, anchor="start", cls="mut", fs=10, w=400):
        self.out.append(f'<text x="{f1(x)}" y="{f1(y)}" text-anchor="{anchor}" class="f-{cls}" font-size="{fs}" font-weight="{w}">{escape(str(s))}</text>')

    def series(self, vals, Y, cls="ink", sw=1.6, dash="", dots=0):
        """A polyline through the non-missing values; a gap in the data breaks the line instead of bridging it."""
        seg: list = []
        for i, v in enumerate(vals):
            if v is None:
                self._flush(seg, cls, sw, dash, dots)
                seg = []
            else:
                seg.append((self.X(i), Y(v)))
        self._flush(seg, cls, sw, dash, dots)

    def _flush(self, seg, cls, sw, dash, dots):
        if len(seg) > 1:
            self.poly(seg, cls, sw, dash)
        elif seg:
            self.dot(seg[0][0], seg[0][1], 2.2, cls)
        if dots:
            for x, y in seg:
                self.dot(x, y, dots, cls)

    def bar(self, i, v, Y, zero, cls, op=0.85, stroke="", dash="", w=None):
        bw = w or BW
        y1, y0 = Y(v), Y(zero)
        self.rect(self.X(i) - bw / 2, min(y0, y1), bw, abs(y1 - y0), cls, op, stroke, dash)

    def side(self, rows):
        """Notes in the right margin: (text, colour class, size, weight) per line."""
        for k, row in enumerate(rows):
            s, cls, fs, w = (list(row) + [None, None, None])[:4]
            self.text(L + PW + 14, 15 + k * 14.5, s, "start", cls or "ink" if cls != "" else "mut", fs or 10.5, w or 400)

    def svg(self) -> str:
        extra = "".join(f' data-{k}="{escape(str(v))}"' for k, v in self.data_attrs.items())
        return (f'<svg viewBox="0 0 {VW} {self.h}" class="fut-svg" role="img" aria-label="{escape(self.label)}" data-n="{self.n}" data-l="{L}" data-slot="{self.slot:.3f}" '
                f'data-vw="{VW}"{extra} preserveAspectRatio="xMidYMid meet">' + "".join(self.out) + "</svg>")


# ------------------------------------------------------------------------------------------------------------------------ shared pieces
def base(p: Panel, D: dict):
    """The window shading, a faint rule at each new week, and nothing else; every panel starts with it."""
    n, w0 = p.n, D["win0"]
    p.rect(L + p.slot * w0, 0, p.slot * (n - w0), p.h, "acc", 0.075)
    wd = [date.fromisoformat(d).weekday() for d in D["dates"]]
    for i in range(1, n):
        if wd[i] <= wd[i - 1]:
            p.rect(L + p.slot * i - 0.35, 0, 0.7, p.h, "grid", 1)


def hgrid(p: Panel, Y, ticks, fmt, zero=None):
    for t in ticks:
        z = zero is not None and t == zero
        p.rect(L, Y(t) - 0.35, PW, 0.7, "mut" if z else "grid", 0.7 if z else 1)
        p.text(L - 6, Y(t) + 3.5, fmt(t), "end", "mut", 10)


def lg_box(cls, op, text, **extra):
    return dict(kind="sq", cls=cls, op=op, text=text, **extra)


def lg_line(cls, text, dash=""):
    return dict(kind="ln", cls=cls, dash=dash, text=text)


def axis(D: dict, top: bool) -> dict:
    n = D["n"]
    p = Panel(n, 52 if top else 34, label=f"Session dates, {d_short(D['dates'][0])} to {d_short(D['dates'][-1])}")
    p.rect(L + p.slot * D["win0"], 0, p.slot * (n - D["win0"]), p.h, "acc", 0.075)
    y0, y1 = (33, 46) if top else (12, 25)
    prev_m = None
    for i, iso in enumerate(D["dates"]):
        day, mon = int(iso[8:]), d_short(iso).split()[1]
        inw = i >= D["win0"]
        p.text(p.X(i), y0, day, "middle", "ink" if inw else "mut", 10, 600 if inw else 400)
        if mon != prev_m:
            p.text(p.X(i), y1, mon, "middle", "acc", 9.5, 600)
            prev_m = mon
    if top:
        base_n = D["base"]["n"]
        if base_n:
            bx0, bx1 = L + p.slot * max(0, D["win0"] - base_n), L + p.slot * D["win0"]
            p.text((bx0 + bx1) / 2, 11, f"baseline: the {base_n} sessions before", "middle", "mut", 10.5, 500)
            p.rect(bx0, 17, bx1 - bx0 - 3, 1.2, "mut", 0.5)
        p.text(L + p.slot * (D["win0"] + (n - D["win0"]) / 2), 11, f"the {n - D['win0']} sessions the agents read", "middle", "acc", 10.5, 600)
        p.rect(L + p.slot * D["win0"], 17, p.slot * (n - D["win0"]) - 2, 1.2, "acc", 0.8)
    return dict(kind="axis", svg=p.svg(), top=top)


def _clean(vals):
    return [v for v in vals if v is not None]


def _ctx_rows(item: dict | None, what: str, span: str = "of the last year") -> list:
    """Right-margin lines saying where a market number sits against its own year: (blank, 'what', '67th percentile of the last year'), kept short since a panel is only so tall."""
    if not item or item.get("pct") is None:
        return []
    return [("", "mut"), (what, "mut"), (f"{history.ordinal(item['pct'])} pct {span}", "ink", 10.5, 600)]


# ------------------------------------------------------------------------------------------------------------------------ the panels
def p_price(D, S):
    n = D["n"]
    ind = D.get("ind") or {}
    lines = ["close_10_ema", "close_50_sma", "close_200_sma", "vwma", "boll_ub"]
    vals = D["h"] + D["l"] + [v for k in lines for v in ind.get(k, [])]
    lo, hi = domain(vals)
    h = 300
    Y = lambda v: 12 + (hi - v) / (hi - lo) * (h - 22)
    p = Panel(n, h, "Price, VWAP and trend lines", "each bar is one day: left tick open, right tick close, line is the low to high range", "Market analyst · futures check",
              legend=[lg_box("pos", 1, "closed up"), lg_box("neg", 1, "closed down"), lg_box("ink", 1, "VWAP dot"), lg_line("acc", "10-day EMA"), lg_line("st", "50-day SMA"),
                      lg_line("pu", "200-day SMA", "5 3"), lg_line("ink", "VWMA", "6 2 1 2"), lg_line("mut", "Bollinger upper", "1 3")])
    base(p, D)
    hgrid(p, Y, nice_ticks(lo, hi, 5), grp)
    if ind:
        p.series(ind["boll_ub"], Y, "mut", 1.2, "1 3")
        p.series(ind["close_200_sma"], Y, "pu", 1.5, "5 3")
        p.series(ind["close_50_sma"], Y, "st", 1.7)
        p.series(ind["vwma"], Y, "ink", 1.3, "6 2 1 2")
        p.series(ind["close_10_ema"], Y, "acc", 1.7)
    for i in range(n):
        o, hh, ll, c, pc = D["o"][i], D["h"][i], D["l"][i], D["c"][i], D["pc"][i]
        if None in (o, hh, ll, c):
            continue
        col, x = ("pos" if c >= (pc if pc is not None else o) else "neg"), p.X(i)
        p.line(x, Y(hh), x, Y(ll), col, 2.2)
        p.line(x - 6, Y(o), x, Y(o), col, 2.2)
        p.line(x, Y(c), x + 6, Y(c), col, 2.2)
    for i, v in enumerate(D["vwap"]):
        if v is not None:
            p.dot(p.X(i), Y(v), 2.1, "ink")
    rows = [(f"{g2(D['c'][-1])} close", "ink", 13, 600)]
    r10 = S.get("chg2w") if S else None
    if r10 is not None:
        rows.append((f"{S['window']} sessions {sg(r10, 1)}%", "pos" if r10 >= 0 else "neg", 10.5, 600))
    rows.append((f"VWAP {g2(D['vwap'][-1])}", "ink") if D["vwap"][-1] else ("", "mut"))
    for key, name, cls in (("close_10_ema", "10-EMA", "acc"), ("close_50_sma", "50-SMA", "st"), ("close_200_sma", "200-SMA", "pu"), ("vwma", "VWMA", "ink"), ("boll_ub", "Boll upper", "mut")):
        if ind.get(key) and ind[key][-1] is not None:
            rows.append((f"{name} {g2(ind[key][-1])}", cls))
    p.side(rows)
    return p


def p_relative(D, S):
    n = D["n"]
    first = lambda a: next((v for v in a if v is not None), None)
    ixd = lambda a: [None if v is None or not first(a) else v / first(a) * 100 for v in a]
    series = [("stock", ixd(D["c"]), "st", 2.4, "")]
    if _clean(D["nifty"]):
        series.append(("nifty", ixd(D["nifty"]), "mut", 1.6, "5 3"))
    if D.get("sector_name") and _clean(D["sector"]):
        series.insert(1, ("sector", ixd(D["sector"]), "acc", 1.7, ""))
    lo, hi = domain([v for _, a, *_ in series for v in a], include=(100,))
    h = 170
    Y = lambda v: 12 + (hi - v) / (hi - lo) * (h - 22)
    p = Panel(n, h, "Stock against its sector and Nifty", f"each line indexed to 100 at the first stored session, {d_short(D['dates'][0])}", "Market analyst (table A7) · check 3",
              legend=[lg_line("st", D["symbol"])] + ([lg_line("acc", D["sector_name"])] if D.get("sector_name") and _clean(D["sector"]) else []) + ([lg_line("mut", "Nifty 50", "5 3")] if _clean(D["nifty"]) else []))
    base(p, D)
    hgrid(p, Y, nice_ticks(lo, hi, 4), lambda t: f"{t:g}", zero=100)
    for _, a, cls, sw, dash in reversed(series):
        p.series(a, Y, cls, sw, dash)
    end = lambda a: next((v for v in reversed(a) if v is not None), None)
    rows = [(f"{D['symbol']} {end(series[0][1]):.1f}", "st", 11, 600)]
    if D.get("sector_name") and _clean(D["sector"]):
        rows.append((f"Sector {end(ixd(D['sector'])):.1f}", "acc", 10.5, 600))
    if _clean(D["nifty"]):
        rows.append((f"Nifty {end(ixd(D['nifty'])):.1f}", "mut", 10.5, 600))
    if S and S.get("chg2w") is not None:
        rows += [("", "mut"), (f"Last {S['window']} sessions:", "mut"), (f"stock {sg(S['chg2w'], 1)}%", "st")]
        if S.get("sector2w") is not None:
            rows.append((f"sector {sg(S['sector2w'], 1)}%", "acc"))
        rows.append((f"Nifty {sg(S['nifty2w'], 1)}%", "mut"))
    p.side(rows)
    return p


def p_volume(D, S):
    n, h = D["n"], 165
    vol = [v / 1e5 if v is not None else None for v in D["vol"]]
    avg = [v / 1e5 if v else None for v in D["vol50"]]
    own = (S or {}).get("own") or {}
    yr = (own["vol_typ250"] / 1e5) if own.get("vol_typ250") else None
    hi = max(_clean(vol) + _clean(avg) + ([yr] if yr else [])) * 1.12
    Y = lambda v: 12 + (hi - v) / hi * (h - 20)
    p = Panel(n, h, "Volume traded (lakh shares)", "against the average of the 50 sessions before each day, and the stock's own year", "Market analyst (table A1) · check 2",
              legend=[lg_box("st", 0.62, "volume"), lg_box("acc", 0.9, "1.5× the 50-day average or more"), lg_line("st", "50-day average", "5 3")]
              + ([lg_line("acc", f"year's typical 10-day average: {yr:.1f} lakh", "2 3")] if yr else []))
    base(p, D)
    hgrid(p, Y, nice_ticks(0, hi, 3), lambda t: f"{t:g}")
    for i, v in enumerate(vol):
        if v is None:
            continue
        r = D["vol"][i] / D["vol50"][i] if D["vol50"][i] else 0
        p.bar(i, v, Y, 0, "acc" if r >= 1.5 else "st", 0.9 if r >= 1.5 else 0.62)
        if r >= 2:
            p.text(p.X(i), Y(v) - 4, f"{r:.1f}×", "middle", "mut", 9)
    p.series(avg, Y, "st", 1.4, "5 3")
    if yr:
        p.line(L, Y(yr), L + PW, Y(yr), "acc", 1.4, "2 3")
    rows = [(f"{d_short(D['dates'][-1])} {vol[-1]:.1f} lakh", "ink", 12, 600)]
    if D["vol50"][-1]:
        rows += [(f"{D['vol'][-1] / D['vol50'][-1]:.2f}× the 50-day average", "mut"), (f"({D['vol50'][-1] / 1e5:.1f} lakh)", "mut")]
    if own.get("vol_pct") is not None:
        rows += [("", "mut"), (f"Last {S['window']} sessions: {own['vol_x250']:.2f}×", "mut"), (f"its year's typical ({history.ordinal(own['vol_pct'])} pct)", "mut")]
    pk = max(range(n), key=lambda i: D["vol"][i] or 0)
    if D["vol50"][pk] and D["vol"][pk] / D["vol50"][pk] >= 2:
        rows += [("", "mut"), (f"Peak {d_short(D['dates'][pk])}:", "mut"), (f"{D['vol'][pk] / 1e5:.0f} lakh, {D['vol'][pk] / D['vol50'][pk]:.1f}×", "acc", 10.5, 600)]
    p.side(rows)
    return p


def p_delivered(D, S):
    n, h = D["n"], 180
    dq = [v / 1e5 if v is not None else None for v in D["dq"]]
    base_dq = (D["base"]["dq"] or 0) / 1e5
    own = (S or {}).get("own") or {}
    yr = (own["typ250"] / 1e5) if own.get("typ250") else None
    hi = max(_clean(dq) + [base_dq] + ([yr] if yr else [])) * 1.12
    Y = lambda v: 12 + (hi - v) / hi * (h - 20)
    p = Panel(n, h, "Delivered shares (lakh)", "shares actually taken home, not squared off the same day", "Market analyst (table A1) · checks 2, 4 and 5",
              legend=[lg_box("pos", 0.85, "up day"), lg_box("neg", 0.85, "down day"), lg_line("st", f"normal: {base_dq:.1f} lakh, the {D['base']['n']}-session average", "5 3")]
              + ([lg_line("acc", f"its year's typical 10-day average: {yr:.1f} lakh", "2 3")] if yr else []))
    base(p, D)
    hgrid(p, Y, nice_ticks(0, hi, 4), lambda t: f"{t:g}")
    for i, v in enumerate(dq):
        if v is None:
            continue
        up = (D["c"][i] or 0) >= (D["pc"][i] or 0)
        p.bar(i, v, Y, 0, "pos" if up else "neg", 0.85)
        r = D["dq"][i] / D["base"]["dq"] if D["base"]["dq"] else 0
        if r >= 1.5:
            p.text(p.X(i), Y(v) - 4, f"{r:.1f}×", "middle", "ink", 9, 600)
    if base_dq:
        p.line(L, Y(base_dq), L + PW, Y(base_dq), "st", 1.4, "5 3")
    if yr:
        p.line(L, Y(yr), L + PW, Y(yr), "acc", 1.4, "2 3")
    rows = [(f"{d_short(D['dates'][-1])} {dq[-1]:.1f} lakh", "ink", 12, 600)]
    if base_dq:
        rows.append((f"{D['dq'][-1] / D['base']['dq']:.2f}× normal ({base_dq:.1f})", "mut"))
    if S and S.get("delivqty_ratio") is not None:
        rows += [("", "mut"), (f"{S['window']} sessions: {S['delivqty_ratio']:.2f}×", "mut"), ("normal on average", "mut")]
    if own.get("pct") is not None:
        rows += [("", "mut"), (f"and {own['x250']:.2f}× its year's", "mut"), (f"typical ({history.ordinal(own['pct'])} percentile)", "ink", 10.5, 600)]
    if S and S.get("deliv_updown") is not None:
        rows += [("", "mut"), (f"Up days {S['deliv_updown']:.2f}× down", "mut"), ("days (check 4)", "mut")]
    p.side(rows)
    return p


def p_delivery_pct(D, S):
    n = D["n"]
    own = (S or {}).get("own") or {}
    yr = own.get("dp_med") is not None          # the stock's own year of delivery %: its median and its 10th-90th percentile band
    h = 190 if yr else 130
    vals = _clean(D["dp"])
    lo, hi = domain(vals + [D["base"]["dp_min"] or min(vals), D["base"]["dp_max"] or max(vals)] + ([own["dp_p10"], own["dp_p90"]] if yr else []))
    Y = lambda v: 12 + (hi - v) / (hi - lo) * (h - 20)
    b = D["base"]
    p = Panel(n, h, "Delivery %", "delivered shares as a share of shares traded" + (", against the 20 sessions before and the stock's own year" if yr else ""), "Market analyst (table A1)",
              legend=[lg_line("st", "delivery %"), lg_box("st", 0.14, f"normal range of the {b['n']} sessions before"), lg_line("mut", f"normal {b['dp']:.1f}%" if b["dp"] else "normal", "5 3")]
              + ([lg_line("acc", f"its year's median {own['dp_med']:.1f}%", "2 3"), lg_line("acc", f"its year's 10th–90th percentile: {own['dp_p10']:.0f}–{own['dp_p90']:.0f}%", "1 3")] if yr else []))
    base(p, D)
    if b["dp_min"] is not None:
        p.rect(L, Y(b["dp_max"]), PW, Y(b["dp_min"]) - Y(b["dp_max"]), "st", 0.11)
    hgrid(p, Y, nice_ticks(lo, hi, 4), lambda t: f"{t:g}%")
    if b["dp"]:
        p.line(L, Y(b["dp"]), L + PW, Y(b["dp"]), "mut", 1.2, "5 3")
    if yr:
        p.line(L, Y(own["dp_p10"]), L + PW, Y(own["dp_p10"]), "acc", 1.1, "1 3")
        p.line(L, Y(own["dp_p90"]), L + PW, Y(own["dp_p90"]), "acc", 1.1, "1 3")
        p.line(L, Y(own["dp_med"]), L + PW, Y(own["dp_med"]), "acc", 1.4, "2 3")
    p.series(D["dp"], Y, "st", 1.9, dots=2.8)
    rows = [(f"{d_short(D['dates'][-1])} {D['dp'][-1]:.1f}%", "ink", 12, 600)]
    if b["dp"]:
        rows += [(f"normal {b['dp']:.1f}%", "mut"), (f"(range {b['dp_min']:.0f}–{b['dp_max']:.0f}%)", "mut")]
    if yr:
        rows += [("", "mut"), (f"Its year: median {own['dp_med']:.1f}%", "mut"), (f"(10th–90th pct {own['dp_p10']:.0f}–{own['dp_p90']:.0f}%)", "mut")]
        if own.get("dp_day_pct") is not None:
            rows.append((f"{d_short(D['dates'][-1])}: {history.ordinal(own['dp_day_pct'])} pct of its days", "ink", 10.5, 600))
        if own.get("dp_pct") is not None and own.get("dp_w") is not None:
            rows += [(f"Last {S['window']} sessions {own['dp_w']:.1f}%:", "mut"), (f"{history.ordinal(own['dp_pct'])} pct of its year", "ink", 10.5, 600)]
    pk = max(range(n), key=lambda i: D["dp"][i] or 0)
    rows += [("", "mut"), (f"Heaviest: {d_short(D['dates'][pk])},", "mut"), (f"{D['dp'][pk]:.1f}%", "acc", 10.5, 600)]
    p.side(rows)
    return p


def p_oi(D, S):
    n, h = D["n"], 200
    cons = sorted(D["contracts"].items(), key=lambda kv: kv[1]["exp"])
    last = D["last"]
    tot = [sum((v["oi"][i] or 0) for _, v in cons) for i in range(n)]
    hi = max(tot) * 1.12 or 1
    Y = lambda v: 14 + (hi - v) / hi * (h - 24)
    live_rank = {name: k for k, (name, v) in enumerate([c for c in cons if c[1]["exp"] >= last])}
    shades = {}
    for k, (name, v) in enumerate(cons):
        if name in live_rank:
            shades[name] = [("st", 0.85), ("acc", 0.85), ("acc", 0.35)][live_rank[name]] if live_rank[name] < 3 else ("mut", 0.5)
        else:
            shades[name] = ("mut", 0.3 if k % 2 == 0 else 0.6)
    # The months still open are stacked; a month that has expired starts hidden, and tapping a name in the legend shows or hides it (futures.js stacks the
    # bars again from the data-con / data-i / data-v on each bar and the data-hi / data-y0 / data-span on the <svg>, so the two drawings agree).
    p = Panel(n, h, "Open interest by contract (lots)", "months still open, stacked; tap a contract below to show or hide it (an expired month starts hidden)",
              "Market analyst (table A4) · futures check",
              legend=[lg_box(shades[name][0], shades[name][1], name if name in live_rank else f"{name} (expired)", con=name, on=name in live_rank) for name, _ in cons])
    p.data_attrs.update(oi=1, hi=f"{hi:.3f}", y0=14, span=h - 24)
    base(p, D)
    hgrid(p, Y, nice_ticks(0, hi, 3), lambda t: (f"{t / 1000:g}k" if t else "0"))
    for i in range(n):
        acc = 0.0
        for name, v in cons:
            x = v["oi"][i]
            if x:
                cls, op = shades[name]
                shown = name in live_rank
                p.rect(p.X(i) - BW / 2, Y(acc + x), BW, Y(acc) - Y(acc + x), cls, op, "card", attrs=f' data-con="{name}" data-i="{i}" data-v="{x:g}"', off=not shown)
                if shown:
                    acc += x
    for name, v in cons:      # the day each contract expired, if it is in view
        if v["exp"] in D["dates"]:
            i = D["dates"].index(v["exp"])
            x = L + p.slot * (i + 1)
            p.line(x, 12, x, h - 8, "ink", 1, "2 3")
            p.text(x - 4, 10, f"{name} expiry", "end", "ink", 9.5, 500)
    rows = [(f"{d_short(D['dates'][-1])} {grp(tot[-1])} lots", "ink", 12, 600)]
    if S and S.get("oi_chg_pct") is not None:
        rows += [(f"{sg(S['oi_chg_pct'], 1)}% in {S['window']} sessions", "mut"), (f"({grp(S['oi_start'])} at the start)", "mut")]
        fl = S.get("flow")
        if fl and S.get("oi_start"):      # the same window with the expired month's last open interest left out: only contracts open on both days count
            net = fl["LB"] + fl["SB"] - fl["SC"] - fl["LU"]
            rows += [("Expired months out:", "mut"), (f"{sg(100 * net / S['oi_start'], 1)}% ({sgi(net)} lots)", "ink", 10.5, 600)]
    live = [(nme, v["oi"][-1]) for nme, v in cons if v["exp"] >= last and v["oi"][-1]]
    if live and tot[-1]:
        rows += [("", "mut"), (" · ".join(f"{nme} {100 * x / tot[-1]:.1f}%" for nme, x in live[:2]), "mut")]
    own = (S or {}).get("own") or {}
    if own.get("oi_pct") is not None:
        rows += [("", "mut"), ("All-month OI is at the", "mut"), (f"{history.ordinal(own['oi_pct'])} percentile", "ink", 10.5, 600), (f"of its last {own['oi_n']} sessions", "mut")]
    p.side(rows)
    return p


def p_fresh_oi(D, S):
    n, h = D["n"], 170
    v = _clean(D["doi"])
    m = max(abs(x) for x in v) * 1.15 if v else 1
    Y = lambda x: 12 + (m - x) / (2 * m) * (h - 30)
    col = {"LB": ("pos", 0.92, ""), "SC": ("hatch-up", 1, "pos"), "SB": ("neg", 0.92, ""), "LU": ("hatch-down", 1, "neg")}
    p = Panel(n, h, "Fresh open interest added or removed (lots)", "expired contracts left out; bar colour is the day type", "Market analyst (tables A2 to A4) · checks 1 and 5",
              legend=[lg_box("pos", 1, "LB long buildup"), lg_box("hatch-up", 1, "SC short covering"), lg_box("neg", 1, "SB short buildup"), lg_box("hatch-down", 1, "LU long unwinding")])
    base(p, D)
    hgrid(p, Y, nice_ticks(-m, m, 4), lambda t: "0" if t == 0 else sgi(t), zero=0)
    for i in range(n):
        d, cl = D["doi"][i], D["cls"][i]
        if d is not None and cl:
            cls, op, st = col[cl]
            p.bar(i, d, Y, 0, cls, op, st)
            if abs(d) >= m * 0.24:
                p.text(p.X(i), Y(d) - 4 if d >= 0 else Y(d) + 11, sgi(d), "middle", "mut", 9)
        p.text(p.X(i), h - 4, cl or "", "middle", "ink", 8.5, 500)
    rows = []
    if D["doi"][-1] is not None:
        rows.append((f"{d_short(D['dates'][-1])} {sgi(D['doi'][-1])} lots · {D['cls'][-1] or '—'}", "ink", 12, 600))
    if S and S.get("flow_days"):
        f = S["flow_days"]
        rows += [("", "mut"), (f"{S['window']} sessions:", "mut"), (f"LB {f['LB']} days · SC {f['SC']}", "mut"), (f"SB {f['SB']} days · LU {f['LU']}", "mut")]
    big = max(range(n), key=lambda i: abs(D["doi"][i] or 0))
    if D["doi"][big] and abs(D["doi"][big]) >= m * 0.6:
        rows += [("", "mut"), (f"{d_short(D['dates'][big])} {sgi(D['doi'][big])}: ", "mut"), ("the largest day", "mut")]
    p.side(rows)
    return p


def p_fut_volume(D, S):
    n, h = D["n"], 150
    bv = D["base"]["fvol"]
    hi = max(_clean(D["fvol"]) + [bv or 0]) * 1.12 or 1
    Y = lambda v: 12 + (hi - v) / hi * (h - 20)
    p = Panel(n, h, "Futures volume (contracts, all months)", f"traded contracts in lots of {D['lot']:,}, against the {D['base']['n']} sessions before", "Market analyst (table A4) · futures check",
              legend=[lg_box("st", 0.62, "volume"), lg_box("acc", 0.9, "1.5× the baseline average or more"), lg_line("st", f"baseline average {bv:,.0f}" if bv else "baseline", "5 3")])
    base(p, D)
    hgrid(p, Y, nice_ticks(0, hi, 3), lambda t: (f"{t / 1000:g}k" if t else "0"))
    for i, v in enumerate(D["fvol"]):
        if v is None:
            continue
        r = v / bv if bv else 0
        p.bar(i, v, Y, 0, "acc" if r >= 1.5 else "st", 0.9 if r >= 1.5 else 0.62)
    if bv:
        p.line(L, Y(bv), L + PW, Y(bv), "st", 1.4, "5 3")
    rows = [(f"{d_short(D['dates'][-1])} {grp(D['fvol'][-1])}", "ink", 12, 600)]
    if bv:
        rows.append((f"{D['fvol'][-1] / bv:.1f}× the baseline", "mut"))
    if S and S.get("futvol_ratio") is not None:
        rows += [("", "mut"), (f"{S['window']} sessions: {S['futvol_ratio']:.2f}×", "mut"), ("the baseline average", "mut")]
    pk = max(range(n), key=lambda i: D["fvol"][i] or 0)
    rows += [("", "mut"), (f"Peak {d_short(D['dates'][pk])} {grp(D['fvol'][pk])}", "mut")]
    p.side(rows)
    return p


def p_basis(D, S):
    n, h = D["n"], 185
    cons = sorted(D["contracts"].items(), key=lambda kv: kv[1]["exp"])
    live = [(name, v) for name, v in cons if v["exp"] >= D["last"]][:2]
    allv = [x for _, v in live for x in v["basis"] if x is not None]
    if not allv:
        return None
    own = (S or {}).get("own") or {}
    # the band describes the near-month contract of each day, so it is drawn only on the days the plotted line (the contract that is near at the last day) was the near month
    band = [b if b and b[2] == live[0][1]["exp"] else None for b in (D.get("basis_band") or [])]
    lo, hi = domain(allv + [x for b in band if b for x in b[:2]], include=(0,))
    Y = lambda v: 12 + (hi - v) / (hi - lo) * (h - 22)
    p = Panel(n, h, "Futures premium over spot (basis %)", "the contract’s close against the stock’s close; it decays to zero at expiry", "Market analyst (tables A2, A3)",
              legend=[lg_line("st", f"{live[0][0]} future")] + ([lg_line("acc", f"{live[1][0]} future", "5 3")] if len(live) > 1 else [])
              + ([lg_box("mut", 0.3, "near month: this stock's usual range at that many days to expiry (middle half of its history)")] if any(band) else []))
    base(p, D)
    hgrid(p, Y, nice_ticks(lo, hi, 4), lambda t: f"{sg(t, 1)}%" if t else "0%", zero=0)
    for i, b in enumerate(band):
        if b:
            p.rect(L + p.slot * i, Y(b[1]), p.slot, max(Y(b[0]) - Y(b[1]), 0.8), "mut", 0.3)
    if len(live) > 1:
        p.series(live[1][1]["basis"], Y, "acc", 1.6, "5 3")
    p.series(live[0][1]["basis"], Y, "st", 1.9, dots=2.4)
    rows = [(d_short(D["dates"][-1]), "ink", 12, 600)]
    for k, (name, v) in enumerate(live):
        if v["basis"][-1] is not None:
            rows.append((f"{name} {sg(v['basis'][-1], 2)}%", "st" if k == 0 else "acc", 10.5, 600))
    bs = own.get("basis")
    if bs:
        rows += [("", "mut"), (f"{bs['contract']}: usual at {bs['dte']} days", "mut"), (f"{sg(bs['p25'], 2)} to {sg(bs['p75'], 2)}% (mid {sg(bs['p50'], 2)})", "ink", 10.5, 600),
                 ("below it: a discount to its norm" if bs["now"] < bs["p25"] else "above it: a rich premium" if bs["now"] > bs["p75"] else "inside the usual range", "mut")]
    rows += [("", "mut"), ("A fast-day close can", "mut"), ("skew it (agent note)", "mut")]
    p.side(rows)
    return p


def p_rsi(D, S):
    r = (D.get("ind") or {}).get("rsi")
    if not r:
        return None
    n, h = D["n"], 130
    Y = lambda v: 10 + (100 - v) / 100 * (h - 18)
    p = Panel(n, h, "RSI (14)", "under 30 oversold, over 70 overbought", "Market analyst", legend=[lg_line("st", "RSI"), lg_box("st", 0.10, "30 to 70")])
    base(p, D)
    p.rect(L, Y(70), PW, Y(30) - Y(70), "st", 0.08)
    hgrid(p, Y, [0, 30, 50, 70, 100], lambda t: f"{t:g}")
    p.series(r, Y, "st", 1.9, dots=2.4)
    lo_i = min(range(n), key=lambda i: r[i])
    rows = [(f"{d_short(D['dates'][-1])} {r[-1]:.2f}", "ink", 12, 600), ("", "mut"), (f"Low {r[lo_i]:.2f} on {d_short(D['dates'][lo_i])}", "mut")]
    p.side(rows)
    return p


def p_macd(D, S):
    ind = D.get("ind") or {}
    if not ind:
        return None
    n, h = D["n"], 150
    allv = _clean(ind["macd"] + ind["macds"] + ind["macdh"])
    m = max(abs(v) for v in allv) * 1.15
    Y = lambda v: 10 + (m - v) / (2 * m) * (h - 18)
    p = Panel(n, h, "MACD (12, 26, 9)", "histogram bars with the MACD and signal lines", "Market analyst",
              legend=[lg_box("pos", 0.7, "histogram above zero"), lg_box("neg", 0.7, "histogram below zero"), lg_line("st", "MACD"), lg_line("acc", "signal")])
    base(p, D)
    hgrid(p, Y, nice_ticks(-m, m, 4), lambda t: "0" if t == 0 else sg(t, 0), zero=0)
    for i, v in enumerate(ind["macdh"]):
        if v is not None:
            p.bar(i, v, Y, 0, "pos" if v >= 0 else "neg", 0.7)
    p.series(ind["macds"], Y, "acc", 1.6)
    p.series(ind["macd"], Y, "st", 1.8)
    p.side([(f"MACD {sg(ind['macd'][-1], 2)}", "st", 11, 600), (f"Signal {sg(ind['macds'][-1], 2)}", "acc", 10.5, 600),
            (f"Histogram {sg(ind['macdh'][-1], 2)}", "pos" if ind["macdh"][-1] >= 0 else "neg", 10.5, 600)])
    return p


def p_atr(D, S):
    a = (D.get("ind") or {}).get("atr")
    if not a:
        return None
    n, h = D["n"], 110
    lo, hi = domain(a)
    Y = lambda v: 12 + (hi - v) / (hi - lo) * (h - 20)
    p = Panel(n, h, "ATR (14)", "average true range in rupees: how far a day usually travels", "Market analyst · stops", legend=[lg_line("st", "ATR")])
    base(p, D)
    hgrid(p, Y, nice_ticks(lo, hi, 3), lambda t: f"{t:g}")
    p.series(a, Y, "st", 1.9)
    rows = [(f"{d_short(D['dates'][-1])} {a[-1]:.2f}", "ink", 12, 600)]
    if D["c"][-1]:
        rows += [(f"{100 * a[-1] / D['c'][-1]:.1f}% of price", "mut"), ("", "mut"), (f"1 ATR below {D['c'][-1]:g}", "mut"), (f"is {D['c'][-1] - a[-1]:,.1f}", "mut")]
    p.side(rows)
    return p


def p_flows(D, S):
    if not any(v is not None for v in D["fii"]):
        return None
    n, h = D["n"], 200
    m = max(abs(v) for v in _clean(D["fii"] + D["dii"])) * 1.15
    Y = lambda v: 12 + (m - v) / (2 * m) * (h - 22)
    p = Panel(n, h, "FII and DII cash flows (₹ cr)", "net buying (up) or selling (down) in the cash market", "Market analyst (backdrop) · money-flow lead", legend=[lg_box("st", 0.88, "FII"), lg_box("acc", 0.75, "DII")])
    base(p, D)
    hgrid(p, Y, nice_ticks(-m, m, 4), lambda t: "0" if t == 0 else ("−" if t < 0 else "+") + f"{abs(t) / 1000:g}k", zero=0)
    for i in range(n):
        f, d = D["fii"][i], D["dii"][i]
        if f is not None:
            p.rect(p.X(i) - 10.5, min(Y(0), Y(f)), 10, abs(Y(f) - Y(0)), "st", 0.88)
        if d is not None:
            p.rect(p.X(i) + 0.5, min(Y(0), Y(d)), 10, abs(Y(d) - Y(0)), "acc", 0.7)
    w = [i for i in range(n) if D["fii"][i] is not None]
    if w and w[0] > 0:
        p.text(L + p.slot * (w[0] / 2), Y(0) - 8, "not stored before " + d_short(D["dates"][w[0]]), "middle", "mut", 9.5)
    rows = [(d_short(D["dates"][-1]), "ink", 12, 600)]
    if D["fii"][-1] is not None:
        rows += [(f"FII {sgi(D['fii'][-1])} cr", "st", 10.5, 600), (f"DII {sgi(D['dii'][-1])} cr", "acc", 10.5, 600)]
    win = [i for i in range(D["win0"], n) if D["fii"][i] is not None]
    if win:
        rows += [("", "mut"), (f"{len(win)} sessions:", "mut"), (f"FII {sgi(sum(D['fii'][i] for i in win))} cr", "st"), (f"DII {sgi(sum(D['dii'][i] for i in win))} cr", "acc")]
    ctx = D.get("ctx") or {}
    if ctx.get("fii10") or ctx.get("dii10"):
        rows += [("", "mut"), ("Against the last year:", "mut")]
        rows += [(f"FII {history.ordinal(ctx['fii10']['pct'])} percentile", "st", 10.5, 600)] if ctx.get("fii10") else []
        rows += [(f"DII {history.ordinal(ctx['dii10']['pct'])} percentile", "acc", 10.5, 600)] if ctx.get("dii10") else []
    p.side(rows)
    return p


def p_positions(D, S):
    if not any(v is not None for v in D["fii_stk"]):
        return None
    n, h = D["n"], 200
    stk = [None if v is None else v / 1e5 for v in D["fii_stk"]]
    idx = [None if v is None else v / 1e5 for v in D["fii_idx"]]
    lo, hi = domain(_clean(stk) + _clean(idx), include=(0,))
    Y = lambda v: 12 + (hi - v) / (hi - lo) * (h - 22)
    p = Panel(n, h, "FII futures positions (lakh contracts, net)", "NSE participant-wise open interest", "Market analyst (backdrop)", legend=[lg_line("st", "stock futures"), lg_line("acc", "index futures", "5 3")])
    base(p, D)
    hgrid(p, Y, nice_ticks(lo, hi, 5), lambda t: "0" if t == 0 else sg(t, 0), zero=0)
    p.series(idx, Y, "acc", 1.7, "5 3")
    p.series(stk, Y, "st", 2.0)
    first = next((v for v in stk if v is not None), None)
    rows = [("Stock futures", "st", 10.5, 600), (f"{sg(stk[-1], 2)} lakh ({d_short(D['dates'][-1])})", "st", 11, 600), (f"was {sg(first, 2)} on {d_short(D['dates'][0])}", "mut"),
            ("", "mut"), ("Index futures", "acc", 10.5, 600), (f"{sg(idx[-1], 2)} lakh", "acc", 11, 600)]
    if D["fii_ls"][-1] is not None:
        rows += [("", "mut"), (f"Index long/short {D['fii_ls'][-1]:.2f}", "mut")]
    ctx = D.get("ctx") or {}
    rows += _ctx_rows(ctx.get("fii_stk"), "Stock futures, last 52 wks:", "")
    p.side(rows)
    return p


def p_vix(D, S):
    v = _clean(D["vix"])
    if not v:
        return None
    n, h = D["n"], 140
    lo, hi = domain(v)
    Y = lambda x: 12 + (hi - x) / (hi - lo) * (h - 20)
    p = Panel(n, h, "India VIX", "the market’s expected volatility", "Market analyst (backdrop)", legend=[lg_line("st", "India VIX")])
    base(p, D)
    hgrid(p, Y, nice_ticks(lo, hi, 3), lambda t: f"{t:g}")
    p.series(D["vix"], Y, "st", 1.9, dots=2.3)
    hi_i = max((i for i in range(n) if D["vix"][i] is not None), key=lambda i: D["vix"][i])
    lo_i = min((i for i in range(n) if D["vix"][i] is not None), key=lambda i: D["vix"][i])
    rows = [(f"{d_short(D['dates'][-1])} {D['vix'][-1]:.2f}", "ink", 12, 600)]
    if D["vix_chg"][-1] is not None:
        rows.append((f"{sg(D['vix_chg'][-1], 1)}% on the day", "mut"))
    rows += [("", "mut"), (f"High {D['vix'][hi_i]:.2f} on {d_short(D['dates'][hi_i])}", "mut"), (f"Low {D['vix'][lo_i]:.2f} on {d_short(D['dates'][lo_i])}", "mut")]
    rows += _ctx_rows((D.get("ctx") or {}).get("vix"), "Level against the last year:", "")
    p.side(rows)
    return p


def p_breadth(D, S):
    if not any(v is not None for v in D["br"]["LB"]):
        return None
    n, h = D["n"], 190
    tot = [sum((D["br"][k][i] or 0) for k in ("LB", "SC", "SB", "LU")) for i in range(n)]
    hi = max(tot) * 1.1 or 1
    Y = lambda v: 12 + (hi - v) / hi * (h - 22)
    p = Panel(n, h, "F&O stocks by day type (count)", "every F&O stock each session: is the whole market building or closing positions", "Market analyst (backdrop)",
              legend=[lg_box("pos", 0.92, "LB long buildup"), lg_box("hatch-up", 1, "SC short covering"), lg_box("neg", 0.92, "SB short buildup"), lg_box("hatch-down", 1, "LU long unwinding")])
    base(p, D)
    hgrid(p, Y, nice_ticks(0, hi, 3), lambda t: f"{t:g}")
    order = (("LB", "pos", 0.92), ("SC", "hatch-up", 1), ("SB", "neg", 0.92), ("LU", "hatch-down", 1))
    for i in range(n):
        acc = 0
        for k, cls, op in order:
            v = D["br"][k][i]
            if v:
                p.rect(p.X(i) - BW / 2, Y(acc + v), BW, Y(acc) - Y(acc + v), cls, op, "card")
                acc += v
    b = {k: D["br"][k][-1] for k in ("LB", "SC", "SB", "LU")}
    rows = [(d_short(D["dates"][-1]), "ink", 12, 600), (f"LB {b['LB']} · SC {b['SC']}", "pos", 10.5, 600), (f"SB {b['SB']} · LU {b['LU']}", "neg", 10.5, 600)]
    lu = max(range(n), key=lambda i: D["br"]["LU"][i] or 0)
    lb = max(range(n), key=lambda i: D["br"]["LB"][i] or 0)
    rows += [("", "mut"), (f"{d_short(D['dates'][lu])}: LU {D['br']['LU'][lu]}", "mut"), (f"{d_short(D['dates'][lb])}: LB {D['br']['LB'][lb]}", "mut")]
    b10 = (D.get("ctx") or {}).get("bull10")
    if b10:
        rows += _ctx_rows(b10, f"Stocks closing up, 10 sessions ({b10['value']:.0f}%):", "")
    p.side(rows)
    return p


def p_events(D, S):
    n, h = D["n"], 96
    counts = D["ann_n"]
    top = max(max(counts), 3)
    Y = lambda v: 22 + (top - v) / top * (h - 40)
    p = Panel(n, h, "NSE filings and expiries", "bars count the day’s filings", "News analyst · market analyst (section B)", legend=[lg_box("st", 0.7, "filings that day"), lg_line("ink", "contract expiry", "1 3")])
    base(p, D)
    for i, v in enumerate(counts):
        if v:
            p.bar(i, v, Y, 0, "st", 0.7)
        p.text(p.X(i), h - 4, v or "", "middle", "mut", 9)
    for v in D["contracts"].values():
        if v["exp"] in D["dates"]:
            i = D["dates"].index(v["exp"])
            x = L + p.slot * (i + 1)
            p.line(x, 4, x, h - 14, "ink", 1, "2 3")
    mx = max(range(n), key=lambda i: counts[i])
    rows = [("Filings in view:", "mut"), (str(sum(counts)), "ink", 12, 600)]
    if counts[mx]:
        rows += [(f"Most: {counts[mx]} on {d_short(D['dates'][mx])}", "mut")]
    p.side(rows)
    return p


# ------------------------------------------------------------------------------------------------------------------------ the page
GROUPS = (
    ("Price and trend", "cash market, NSE bars and the indicators the app computes", (p_price, p_relative)),
    ("Volume and delivery", "cash market: how much traded, and how much of it was taken home", (p_volume, p_delivered, p_delivery_pct)),
    ("Futures", "NSE F&O bhavcopy: who is positioned, and how fresh the positions are", (p_oi, p_fresh_oi, p_fut_volume, p_basis)),
    ("Indicators the agents can pick", "momentum and volatility, computed from the same price history the app uses", (p_rsi, p_macd, p_atr)),
    ("The market around it", "the same sessions, market-wide", (p_flows, p_positions, p_vix, p_breadth)),
    ("Filings and events", "what was filed with the exchange, by day", (p_events,)),
)


def build(D: dict, S: dict) -> list[dict]:
    """The page's panels and group headings in order: [{'kind': 'axis'|'group'|'panel', ...}]. Panels without data (no FII file, no indicators) are left out."""
    out = [axis(D, True)]
    for title, note, fns in GROUPS:
        panels = []
        for fn in fns:
            p = fn(D, S)
            if p is not None:
                panels.append(dict(kind="panel", title=p.title, sub=p.sub, read=p.read, legend=p.legend, svg=p.svg()))
        if panels:
            out.append(dict(kind="group", title=title, note=note))
            out += panels
    out.append(axis(D, False))
    return out


def day_tips(D: dict) -> list[dict]:
    """One compact readout per session for the hover card that follows the pointer down every panel."""
    tips = []
    near = next(iter(sorted(D["contracts"].values(), key=lambda v: v["exp"])), None) if D.get("contracts") else None
    for i, iso in enumerate(D["dates"]):
        rows = [("Close", f"{g2(D['c'][i])} ({sg(D['chg'][i], 2)}%)" if D["c"][i] is not None else "—")]
        if D["vol50"][i]:
            rows.append(("Volume", f"{D['vol'][i] / 1e5:.1f} lakh · {D['vol'][i] / D['vol50'][i]:.2f}× 50-day"))
        if D["base"]["dq"] and D["dq"][i] is not None:
            rows.append(("Delivered", f"{D['dq'][i] / 1e5:.1f} lakh · {D['dq'][i] / D['base']['dq']:.2f}× normal · {D['dp'][i]:.1f}%"))
        if D["oi_all"][i] is not None:
            rows.append(("All-month OI", f"{grp(D['oi_all'][i])} lots" + (f" · {sgi(D['doi'][i])} {D['cls'][i] or ''}".rstrip() if D['doi'][i] is not None else "")))
            rows.append(("Futures volume", grp(D["fvol"][i])))
        if near and near["basis"][i] is not None:
            rows.append(("Near basis", f"{sg(near['basis'][i], 2)}%"))
        if D["nifty"][i] is not None:
            rows.append(("Nifty / VIX", f"{g2(D['nifty'][i])} ({sg(D['nifty_chg'][i], 2)}%)" + (f" · {D['vix'][i]:.2f}" if D["vix"][i] is not None else "")))
        if D["fii"][i] is not None:
            rows.append(("FII / DII cash", f"{sgi(D['fii'][i])} / {sgi(D['dii'][i])} cr"))
        tips.append(dict(date=iso, label=f"{DOW[date.fromisoformat(iso).weekday()]} {d_short(iso)}", rows=rows))
    return tips

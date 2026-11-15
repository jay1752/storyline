"""The twelve indicators the market analyst can ask for, and the weekly stage, worked out from daily bars in plain Python.

The definitions are the ones the agents' own tool uses (the stockstats library), so the figures on the page match what the agents read:
    EMA(n)     exponentially weighted, span n, adjust=True (each point weighted by (1 - 2/(n+1))^age), from the first bar
    SMA(n)     plain average of the last n bars, from the first bar (a shorter window until n bars exist)
    RSI(14)    100 x U / (U + D), U and D the smoothed (alpha = 1/14) up and down moves of the close
    MACD       EMA12 - EMA26; signal = EMA9 of it; histogram = MACD - signal
    ATR(14)    smoothed (alpha = 1/14) true range, true range = max(high-low, |high-prev close|, |low-prev close|)
    VWMA(14)   sum(typical price x volume) / sum(volume) over 14 bars, typical price = (high+low+close)/3
    Bollinger  20-bar SMA with bands at 2 sample standard deviations
Bars are dicts with open, high, low, close, volume, oldest first. Every function returns a list the same length as its input.
"""
import math
from datetime import date, timedelta

INDICATORS = ("close_10_ema", "close_50_sma", "close_200_sma", "macd", "macds", "macdh", "rsi", "boll", "boll_ub", "boll_lb", "atr", "vwma")


def ema(values: list[float], span: int) -> list[float]:
    """pandas ewm(span=span, adjust=True, min_periods=1): a weighted mean with weights (1 - alpha)^age, alpha = 2 / (span + 1)."""
    return _ewm(values, 2.0 / (span + 1))


def smma(values: list[float], window: int) -> list[float]:
    """The same weighted mean with alpha = 1 / window (Wilder's smoothing)."""
    return _ewm(values, 1.0 / window)


def _ewm(values: list[float], alpha: float) -> list[float]:
    keep, num, den, out = 1.0 - alpha, 0.0, 0.0, []
    for x in values:
        num = x + keep * num
        den = 1.0 + keep * den
        out.append(num / den)
    return out


def sma(values: list[float], n: int) -> list[float]:
    out, run = [], 0.0
    for i, x in enumerate(values):
        run += x
        if i >= n:
            run -= values[i - n]
        out.append(run / min(i + 1, n))
    return out


def rolling_std(values: list[float], n: int) -> list[float]:
    """Sample standard deviation (n - 1) over the last n values; NaN for the first bar, as pandas gives."""
    out = []
    for i in range(len(values)):
        w = values[max(0, i - n + 1): i + 1]
        if len(w) < 2:
            out.append(float("nan"))
            continue
        m = sum(w) / len(w)
        out.append(math.sqrt(sum((x - m) ** 2 for x in w) / (len(w) - 1)))
    return out


def rsi(close: list[float], n: int = 14) -> list[float]:
    up = [0.0] + [max(close[i] - close[i - 1], 0.0) for i in range(1, len(close))]
    down = [0.0] + [max(close[i - 1] - close[i], 0.0) for i in range(1, len(close))]
    u, d = smma(up, n), smma(down, n)
    out = [100.0 * a / (a + b) if (a + b) != 0 else 50.0 for a, b in zip(u, d)]
    if out:
        out[0] = 50.0
    return out


def true_range(high: list[float], low: list[float], close: list[float]) -> list[float]:
    out = []
    for i in range(len(close)):
        if i == 0:
            out.append(0.0)       # no previous close: stockstats zeroes the undefined first range
            continue
        out.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))
    return out


def atr(high, low, close, n: int = 14) -> list[float]:
    return smma(true_range(high, low, close), n)


def vwma(high, low, close, volume, n: int = 14) -> list[float]:
    tpv = [((h + l + c) / 3.0) * v for h, l, c, v in zip(high, low, close, volume)]
    out = []
    for i in range(len(close)):
        lo = max(0, i - n + 1)
        v = sum(volume[lo: i + 1])
        out.append(sum(tpv[lo: i + 1]) / v if v else 0.0)
    return out


def compute_all(bars: list[dict]) -> dict[str, list[float]]:
    """All twelve indicators over `bars` (oldest first)."""
    close = [b["close"] for b in bars]
    high = [b["high"] for b in bars]
    low = [b["low"] for b in bars]
    vol = [b["volume"] or 0 for b in bars]
    macd_line = [a - b for a, b in zip(ema(close, 12), ema(close, 26))]
    signal = ema(macd_line, 9)
    mid, sd = sma(close, 20), rolling_std(close, 20)
    return {
        "close_10_ema": ema(close, 10), "close_50_sma": sma(close, 50), "close_200_sma": sma(close, 200),
        "macd": macd_line, "macds": signal, "macdh": [a - b for a, b in zip(macd_line, signal)],
        "rsi": rsi(close, 14), "boll": mid, "boll_ub": [m + 2 * s for m, s in zip(mid, sd)], "boll_lb": [m - 2 * s for m, s in zip(mid, sd)],
        "atr": atr(high, low, close, 14), "vwma": vwma(high, low, close, vol, 14),
    }


# ------------------------------------------------------------------------------------------------------------------------ weekly stage
def _friday_on_or_after(d: date) -> date:
    return d + timedelta(days=(4 - d.weekday()) % 7)


def weekly_close(dated: list[tuple[str, float]]) -> dict[date, float]:
    """{week-ending Friday: the last close that week} from (iso date, close) pairs, oldest first (pandas resample('W-FRI').last())."""
    out: dict[date, float] = {}
    for iso, c in dated:
        out[_friday_on_or_after(date.fromisoformat(iso))] = c
    return out


def stage(daily: list[tuple[str, float]], nifty_daily: list[tuple[str, float]]) -> dict:
    """Weinstein's stage on the 30-week average and the stock's strength against Nifty (Mansfield), with the slope of the average over 5 weeks.
    2 = above a rising average and stronger than Nifty; 4 = below a falling one and weaker; 1, 3 or 1/3 when the average is flat (after a fall,
    after a rise, or unclear); a trailing ? marks a transition or a mixed read. {} when there are not enough weeks (a new listing)."""
    w = sorted(weekly_close(daily).items())
    if len(w) < 36:                      # the 30-week average needs 30 weeks, and its slope compares it with 5 weeks earlier
        return {}
    weeks = [d for d, _ in w]
    closes = [c for _, c in w]
    ma = [None] * 29 + [sum(closes[i - 29: i + 1]) / 30 for i in range(29, len(closes))]
    nw = sorted(weekly_close(nifty_daily).items())
    nmap, ni, last = {}, 0, None
    for d in weeks:                      # Nifty's weekly close on each of the stock's weeks, carried forward over a gap
        while ni < len(nw) and nw[ni][0] <= d:
            last = nw[ni][1]
            ni += 1
        nmap[d] = last
    rs = [c / nmap[d] if nmap[d] else None for d, c in zip(weeks, closes)]
    mrs = None
    if len(rs) >= 52 and all(x is not None for x in rs[-52:]):
        mrs = 100 * (rs[-1] / (sum(rs[-52:]) / 52) - 1)
    slope = 100 * (ma[-1] / ma[-6] - 1)
    last_close = daily[-1][1]
    above = last_close > ma[-1]
    mrs_v = mrs if mrs is not None else 0.0
    if above and slope > 0.5 and mrs_v > 0:
        st = "2"
    elif not above and slope < -0.5 and mrs_v < 0:
        st = "4"
    elif abs(slope) <= 0.5:
        prior = 100 * (ma[-6] / ma[-27] - 1) if len(ma) >= 27 and ma[-27] else 0.0
        st = "3" if prior > 3 else ("1" if prior < -3 else "1/3")
    elif above and slope > 0.5:
        st = "2?"
    elif above:
        st = "1>2?"
    else:
        st = "2>3?" if slope > 0.5 else "4?"
    return {"stage": st, "wma30": ma[-1], "wma30_slope": slope, "mrs": mrs}

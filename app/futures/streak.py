"""How long a stock has held a high money-flow score.

The score itself is worked out from the stored days whenever a page is built, so it has no history of its own. This module keeps one small row per stock
per session (score_day: the score as at that session's close) and counts from it: a stock at +4 or more today is on "day N" when its score has been +4 or
more for N sessions running, and the same for +5. The rows are written after each pull (pull.run) and can be filled for the stored sessions with
`record(conn, backfill=True)`. A row is the score as the rules stood when it was written: a later rule change does not rewrite old rows.
"""
from app.futures import derive

STRONG = 4          # "money clearly in": the level whose first day the user wants to see
TOP = 5


def record(conn, backfill: bool = False, days: int = 3) -> int:
    """Write the score of every F&O stock for the last `days` sessions that have no row yet (every stored session when backfill). Returns the rows added."""
    sess = derive.sessions(conn)
    if not sess:
        return 0
    want = sess if backfill else sess[-days:]
    have = {(r["symbol"], r["date"]) for r in conn.execute("SELECT symbol, date FROM score_day WHERE date >= ?", (want[0],))}
    n = 0
    for s in derive.fno_symbols(conn):
        for d in want:
            if (s, d) in have:
                continue
            D = derive.stock_series(conn, s, until=d, light=True)
            if not D or D["last"] != d:              # the stock did not trade (or was not in F&O) that session
                continue
            sc = derive.summary(D, conn, s).get("score")
            if sc is None:                           # not enough sessions before it to score
                continue
            conn.execute("INSERT OR REPLACE INTO score_day (symbol, date, score) VALUES (?,?,?)", (s, d, int(sc)))
            n += 1
        conn.commit()
    return n


def _run(scores: list[int | None], level: int) -> int:
    """Sessions running, ending at the last one, with the score at `level` or more; a session with no row ends the run."""
    k = 0
    for x in reversed(scores):
        if x is None or x < level:
            break
        k += 1
    return k


def streaks(conn, last: str | None = None) -> dict[str, dict]:
    """{symbol: {day4, day5, since4, since5, prev, capped}} for stocks whose latest stored score is STRONG or more. day4 counts sessions at +4 or more, day5 at +5;
    since* is the first session of that run; prev is the score the session before the run began; capped is True when the run reaches back to the first stored row."""
    sess = derive.sessions(conn)
    if not sess:
        return {}
    last = last or sess[-1]
    sess = [d for d in sess if d <= last]
    pos = {d: i for i, d in enumerate(sess)}
    by: dict[str, list] = {}
    for r in conn.execute("SELECT symbol, date, score FROM score_day WHERE date <= ? ORDER BY date", (last,)):
        if r["date"] in pos:
            by.setdefault(r["symbol"], [None] * len(sess))[pos[r["date"]]] = r["score"]
    out = {}
    for s, sc in by.items():
        if sc[-1] is None or sc[-1] < STRONG:
            continue
        d4, d5 = _run(sc, STRONG), _run(sc, TOP)
        first = len(sc) - d4
        out[s] = dict(day4=d4, day5=d5, since4=sess[first], since5=sess[len(sc) - d5] if d5 else None,
                      prev=sc[first - 1] if first > 0 else None, capped=first == 0 or sc[first - 1] is None)
    return out


def label(st: dict | None, score: int | None) -> str | None:
    """'Day 3 at +5' / 'Day 2 at +4 or more'; None when the stock is not at +4 or more."""
    if not st or score is None or score < STRONG:
        return None
    if score >= TOP and st["day5"]:
        return f"Day {st['day5']} at +5" + (f" (day {st['day4']} at +4 or more)" if st["day4"] > st["day5"] else "")
    return f"Day {st['day4']} at +4 or more"

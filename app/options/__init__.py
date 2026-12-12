"""Options lab: a local-only Platform admin tab beside the Futures tracker. It back-tests an option strategy on any index or F&O stock over the
stored end-of-day option chains, then checks the same rule against a live chain snapshot and says whether to enter, wait or exit.

It runs only where the Futures tracker runs (app.futures.enabled()). Its data is not in this repo: the chain history and the daily panel are
built by ~/fno-agents/scripts/opt_hist.py and opt_day.py, and the live snapshot is written by ~/fno-agents/scripts/opt_live.py from INDmoney's
option chain. Nothing here places an order.

    data     where the files are and how they are read (cached)
    engine   pricing, strike picking, the back-test and its statistics
    live     the live snapshot, the entry check and the open-trade check
"""

"""Futures tracker: a local-only Platform admin tab that keeps NSE's daily cash and stock-futures record for every F&O stock, shows it day by
day, and starts the trade agents on a stock.

It exists only on the developer's own machine. Everything here is behind enabled(): the routes, the admin tab, the ingestion source and the
scheduled job are registered only when it is true, so the deployed app (tenetfolio.com) carries the code but never runs it. The data lives in
its own file, data/futures.db, which the deploy (an rsync of app/) never copies.

    store     the SQLite file and its schema
    nse       downloading NSE's files and reading them
    pull      the daily pull: fetch what is missing, store it, derive the day
    indicators, derive, charts   what the pages show, computed from the stored days
    source    the ingestion-runner entry the scheduler and the Pull button use
"""
import logging
import os

logger = logging.getLogger(__name__)

_TRUE = ("1", "true", "yes", "on")


def enabled() -> bool:
    """True only when FUTURES_TRACKER is switched on in this machine's environment, and never on an HTTPS deployment: COOKIE_SECURE=true is how
    the live app marks itself, so a stray copy of the setting there is ignored rather than honoured."""
    if os.environ.get("FUTURES_TRACKER", "").strip().lower() not in _TRUE:
        return False
    if os.environ.get("COOKIE_SECURE", "false").strip().lower() == "true":
        logger.warning("FUTURES_TRACKER is set but COOKIE_SECURE=true marks a deployed app: the futures tracker stays off")
        return False
    return True

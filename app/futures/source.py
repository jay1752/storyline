"""The futures tracker's pull as an ingestion source, so the app's scheduler, its job table and the admin's Run buttons treat it like every other job:
a row in ingestion_runs per run, status and rows written visible in Admin, Run now, a daily schedule.

The pull writes data/futures.db, not the market.db connection the runner hands in, so that connection is left unused. Registered in
runner.SOURCES only when the futures tracker is enabled on this machine (app/futures/__init__.py)."""
from app.futures import pull
from app.ingestion.base import DataSource


class FuturesTrackerSource(DataSource):
    name = "futures_tracker"

    def ingest_quarterly(self, conn, limit=None, symbol=None, progress=None) -> int:
        raise NotImplementedError("futures_tracker keeps daily NSE data only; there is nothing quarterly to ingest.")

    def ingest_prices(self, conn, limit=None, symbol=None, progress=None) -> int:
        """Bring the tracker up to date. `limit` is how many recent sessions to hold (Run ingestion with a limit of 120 backfills a longer history)."""
        return pull.run(progress=progress, sessions=limit or pull.DEFAULT_SESSIONS)


class UsSectorSource(DataSource):
    """The US sector tab's daily step: sector fund history, the S&P 500 list, then the runs, triggers and back-test cards."""
    name = "us_sector"

    def ingest_quarterly(self, conn, limit=None, symbol=None, progress=None) -> int:
        raise NotImplementedError("us_sector keeps daily sector-fund closes only; there is nothing quarterly to ingest.")

    def ingest_prices(self, conn, limit=None, symbol=None, progress=None) -> int:
        from app.futures import store, us_sector
        with store.connect() as fconn:
            return us_sector.refresh(fconn, progress=progress)

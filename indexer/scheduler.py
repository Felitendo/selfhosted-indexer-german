"""Alternative zu systemd/cron: Endlosschleife, startet nightly täglich um NIGHTLY_AT (TZ).
Mit SCAN_INTERVAL_MIN kommt dazwischen regelmäßig ein Scan neuer Artikel dazu.

python -m indexer.scheduler
"""
import datetime as dt
import logging
import threading
import time
from zoneinfo import ZoneInfo

from . import config, jobs, nightly

log = logging.getLogger("scheduler")


def next_run(now):
    h, m = (int(x) for x in config.NIGHTLY_AT.split(":"))
    target = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if target <= now:
        target += dt.timedelta(days=1)
    return target


def scan_loop(stop):
    """Zwischen-Scan sofort und dann alle SCAN_INTERVAL_MIN Minuten (ab Start gerechnet).
    Dauert ein Scan länger, folgt der nächste nach einer Minute Pause."""
    while not stop.is_set():
        t0 = time.monotonic()
        try:
            nightly.scan_new()
        except Exception:
            log.exception("Zwischen-Scan fehlgeschlagen, nächster Versuch in %d min", config.SCAN_INTERVAL_MIN)
        stop.wait(max(60, config.SCAN_INTERVAL_MIN * 60 - (time.monotonic() - t0)))


def main():
    config.setup_logging()
    tz = ZoneInfo(config.TZ)
    # Aufträge aus dem Dashboard (Backfill erweitern) parallel zur Nightly-Uhr abarbeiten
    threading.Thread(target=jobs.loop, name="jobs", daemon=True).start()
    if config.SCAN_INTERVAL_MIN > 0:
        threading.Thread(target=scan_loop, args=(threading.Event(),), name="zwischen-scan", daemon=True).start()
    if config.RUN_ON_START:
        nightly.run()
    while True:
        target = next_run(dt.datetime.now(tz))
        log.info("Nächster Nightly-Lauf: %s", target.isoformat())
        while (remaining := (target - dt.datetime.now(tz)).total_seconds()) > 0:
            time.sleep(min(remaining, 300))
        try:
            nightly.run()
        except Exception:
            log.exception("Nightly fehlgeschlagen")


if __name__ == "__main__":
    main()

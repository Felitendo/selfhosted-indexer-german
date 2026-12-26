"""Nightly: Scan → Deobfuskation → Tiefen-Portion → Prune. Mit Lock gegen Doppelläufe.
Jeder Lauf wird in `runs` protokolliert (Dashboard).

python -m indexer.nightly
"""
import fcntl
import logging
import os
import sys
import time

from . import backfill, config, db, deobfuskate, prune, scan

log = logging.getLogger("nightly")


def run():
    lock_path = os.path.join(os.path.dirname(config.DB_PATH) or ".", "nightly.lock")
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.warning("Nightly läuft bereits (oder ein Backfill hält die Sperre) – Abbruch")
            rid = db.run_start("nightly")
            db.run_end(rid, False, "übersprungen: Sperre belegt (Backfill/Nightly läuft)")
            return 1
        t0 = time.time()
        run_id = db.run_start("nightly")
        try:
            rc, info = _steps()
        except Exception as e:
            db.run_end(run_id, False, f"Abbruch: {e}")
            raise
        db.run_end(run_id, rc == 0, f"{info} ({(time.time() - t0) / 60:.0f} min)")
        log.info("=== Nightly fertig in %.0f min ===", (time.time() - t0) / 60)
        return rc


def _steps():
    """Die Schritte des Nacht-Laufs. -> (Rückgabecode, Kurzinfo fürs Dashboard)"""
    log.info("=== Nightly: Scan ===")
    try:
        scan.run()
    except scan.ServerUnavailable as e:
        log.error("%s – Prune wird übersprungen", e)
        return 1, f"Scan fehlgeschlagen: {e}"
    problems = []
    log.info("=== Nightly: Deobfuskation (PAR2/NFO) ===")
    try:
        deobfuskate.run()
    except Exception:
        log.exception("Deobfuskation fehlgeschlagen – weiter")
        problems.append("Deobfuskation")
    log.info("=== Nightly: Deep-Portion ===")
    try:
        backfill.deep_night_portion()
    except Exception:
        log.exception("Deep-Portion fehlgeschlagen")
        problems.append("Tiefen-Portion")
    log.info("=== Nightly: Prune ===")
    prune.run()
    return (1, "Fehler in: " + ", ".join(problems)) if problems else (0, "Scan, Deobfuskation, Tiefe, Prune ok")


def main():
    config.setup_logging()
    sys.exit(run())


if __name__ == "__main__":
    main()

"""Leert releases/articles/state (z. B. nach Änderungen an der Normalisierung).
Wartet auf einen laufenden Nightly (gleicher Lock).

python -m indexer.reset --yes
"""
import fcntl
import os
import sys

from . import config, db


def main():
    config.setup_logging()
    if "--yes" not in sys.argv:
        raise SystemExit("Sicherheitsabfrage: mit --yes aufrufen")
    lock_path = os.path.join(os.path.dirname(config.DB_PATH) or ".", "nightly.lock")
    live_path = os.path.join(os.path.dirname(config.DB_PATH) or ".", "live.lock")
    with open(lock_path, "w") as lock, open(live_path, "w") as live:
        fcntl.flock(lock, fcntl.LOCK_EX)
        fcntl.flock(live, fcntl.LOCK_EX)  # auch kein Scan neuer Artikel nebenher
        conn = db.connect()
        with conn:
            conn.execute("DELETE FROM articles")
            conn.execute("DELETE FROM releases")
            conn.execute("DELETE FROM state")
        conn.execute("VACUUM")
        conn.close()
    print("DB geleert")


if __name__ == "__main__":
    main()

"""Backfill-Aufträge aus dem Dashboard: API-Key, Prüfung, Ausführung, Sperre, Abbruch.

python3 -m unittest tests.test_jobs -v
"""
import fcntl
import importlib
import json
import os
import socketserver
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from tests.test_multiserver import GROUPS, N, make_provider


class Jobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = dict(os.environ)
        cls.p1 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_provider(1000))
        cls.p2 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_provider(500000))
        for s in (cls.p1, cls.p2):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        cls.tmp = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.p1, cls.p2):
            s.shutdown()
        os.environ.clear()
        os.environ.update(cls._env)
        from indexer import config
        importlib.reload(config)

    def setUp(self):
        self.db_path = os.path.join(self.tmp, f"{self._testMethodName}.db")
        os.environ.update(
            NNTP_HOST="127.0.0.1", NNTP_PORT=str(self.p1.server_address[1]), NNTP_USER="u", NNTP_PASS="p",
            NNTP_SSL="0", NNTP2_HOST="127.0.0.1", NNTP2_PORT=str(self.p2.server_address[1]), NNTP2_USER="u",
            NNTP2_PASS="p", NNTP2_SSL="0", DB_PATH=self.db_path, GROUPS=",".join(GROUPS), XOVER_BLOCK="4",
            BACKFILL_ARTICLES="10", SCAN_CONNECTIONS="2", MIN_SIZE_MB="0", OBFUSKATE_GROUPS="none",
            API_KEY="secret", TMDB_API_KEY="", PYTHONPATH=os.getcwd())
        from indexer import config
        importlib.reload(config)
        from indexer import db, scan, backfill, jobs, status  # noqa
        for m in (db, scan, backfill, jobs, status):
            importlib.reload(m)
        self.db, self.scan, self.jobs, self.status = db, scan, jobs, status
        db.connect().close()
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), status.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.http.server_address[1]}"

    def tearDown(self):
        self.http.shutdown()

    def post(self, path, obj):
        req = urllib.request.Request(self.base + path, data=json.dumps(obj).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def sql(self, q, *a):
        c = sqlite3.connect(self.db_path)
        try:
            return c.execute(q, a).fetchall()
        finally:
            c.close()

    def job(self, **kw):
        p = {"apikey": "secret", "server": "sekundär", "days": 2, "groups": ["alt.binaries.g1"]}
        p.update(kw)
        return self.post("/jobs", p)

    def test_auth_and_validation(self):
        self.assertEqual(self.job(apikey="falsch")[0], 403)
        self.assertEqual(self.job(apikey="")[0], 403)
        self.assertEqual(self.job(days=0)[0], 400)
        self.assertEqual(self.job(days=9999)[0], 400)
        self.assertEqual(self.job(server="gibtsnicht")[0], 400)
        self.assertEqual(self.job(groups=["alt.binaries.fremd"])[0], 400, "nur konfigurierte Gruppen")
        self.assertEqual(self.job(connections=500)[0], 400)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM jobs")[0][0], 0, "nichts eingereiht")
        os.environ["API_KEY"] = ""
        from indexer import config
        importlib.reload(config)
        st, body = self.job()
        self.assertEqual((st, body["error"][:15]), (403, "Steuerung aus: "), "ohne API_KEY keine Steuerung")

    def test_job_runs_backfill_on_secondary(self):
        self.scan.run()
        st, body = self.job(days=2, connections=3)
        self.assertEqual(st, 200)
        jid = body["id"]
        d = self.status.data()["control"]
        self.assertEqual(d["jobs"][0]["status"], "wartet")
        self.assertEqual(self.jobs.run_next(poll=0.2), jid)
        status, info = self.sql("SELECT status, info FROM jobs WHERE id=?", jid)[0]
        self.assertEqual(status, "fertig", info)
        got = sorted(int(m.split("-")[1].split("@")[0]) for m, in
                     self.sql("SELECT message_id FROM articles WHERE grp='alt.binaries.g1'"))
        self.assertEqual(got, list(range(N)), "Backfill lief komplett")
        self.assertTrue(any("|" in k for k, in self.sql("SELECT k FROM bf_done")), "auf dem Zweitserver")
        cmd, env = self.jobs.command(self.jobs.validate({"server": "sekundär", "days": 2,
                                                         "groups": ["alt.binaries.g1"], "connections": 3}))
        self.assertIn("--share", cmd)
        self.assertEqual(env["NNTP2_CONNECTIONS"], "3")

    def test_waits_for_lock_and_cancel(self):
        jid = self.job()[1]["id"]
        lock = open(os.path.join(self.tmp, "nightly.lock"), "w")
        fcntl.flock(lock, fcntl.LOCK_EX)  # anderer Backfill/Nacht-Lauf hält die Sperre
        try:
            self.assertIsNone(self.jobs.run_next(poll=0.2))
            self.assertEqual(self.sql("SELECT status FROM jobs WHERE id=?", jid)[0][0], "wartet")
            self.assertIn("Sperre", self.sql("SELECT info FROM jobs WHERE id=?", jid)[0][0])
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
        self.assertEqual(self.post("/jobs/cancel", {"apikey": "secret", "id": jid})[0], 200)
        self.assertEqual(self.sql("SELECT status FROM jobs WHERE id=?", jid)[0][0], "abgebrochen")

    def test_cancel_while_running(self):
        jid = self.job()[1]["id"]
        self.jobs.command = lambda v: ([sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ))
        t0 = time.time()
        threading.Timer(0.8, lambda: self.post("/jobs/cancel", {"apikey": "secret", "id": jid})).start()
        self.jobs.run_next(poll=0.2)
        self.assertLess(time.time() - t0, 10, "Prozess wurde beendet")
        self.assertEqual(self.sql("SELECT status FROM jobs WHERE id=?", jid)[0][0], "abgebrochen")


if __name__ == "__main__":
    unittest.main()

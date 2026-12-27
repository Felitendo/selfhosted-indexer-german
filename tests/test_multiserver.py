"""Mehrere Provider + TMDB + kleine Fixes.

Zwei Fake-Provider führen DIESELBEN Artikel (gleiche Message-IDs) unter VERSCHIEDENEN
Artikelnummern – wie zwei echte Provider. Geprüft wird, dass Nummern nie gemischt werden,
der Tiefen-Backfill sich lückenlos und ohne Duplikate auf beide verteilt, TMDB-Titel
gefunden werden und die kleinen Fixes greifen.

python3 -m unittest tests.test_multiserver -v
"""
import importlib
import json
import os
import socketserver
import sqlite3
import tempfile
import threading
import time
import unittest
import zlib
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

N = 40                      # Artikel je Gruppe, Artikel i ist (N - i) Stunden alt
T0 = time.time() - N * 3600
GROUPS = ("alt.binaries.g1", "alt.binaries.g2")


def article(grp, i):
    g = grp[-2:]
    return (f'Film.{g}.Nr{i:02d}.German.1080p - "f{g}{i}.rar" yEnc (1/1)', f"p{g}@x",
            formatdate(T0 + i * 3600), f"<{g}-{i}@x>", 60_000_000)


def make_provider(offset, min_i=0, flaky=None):
    """min_i > 0: kürzere Retention – nur Artikel ab Index min_i vorhanden.
    flaky(a, b) -> True: bei XOVER a-b die Verbindung kappen (wie "Connection reset by peer")."""
    class Provider(socketserver.StreamRequestHandler):
        def w(self, s):
            self.wfile.write(s.encode() + b"\r\n")

        def handle(self):
            self.w("200 ready")
            grp, gz = None, False
            for raw in self.rfile:
                cmd, _, arg = raw.decode().strip().partition(" ")
                cmd = cmd.upper()
                if cmd == "AUTHINFO":
                    self.w("381 pass" if arg.upper().startswith("USER") else "281 ok")
                elif cmd == "GROUP":
                    if arg not in GROUPS:
                        self.w("411 no such group")
                        continue
                    grp = arg
                    self.w(f"211 {N - min_i} {offset + min_i} {offset + N - 1} {arg}")
                elif cmd == "XFEATURE":
                    gz = True
                    self.w("290 ok")
                elif cmd in ("XOVER", "OVER"):
                    a, b = (int(v) for v in arg.split("-"))
                    if flaky and flaky(a, b, grp):
                        return  # Verbindung weg
                    body = ""
                    for num in range(max(a, offset + min_i), min(b, offset + N - 1) + 1):
                        s, f, d, m, by = article(grp, num - offset)
                        body += f"{num}\t{s}\t{f}\t{d}\t{m}\t\t{by}\t10\r\n"
                    if not body:
                        self.w("420 no articles")
                    elif gz:
                        self.w("224 overview [COMPRESS=GZIP]")
                        self.wfile.write(zlib.compress((body + ".\r\n").encode()))
                    else:
                        self.w("224 overview")
                        self.wfile.write(body.encode() + b".\r\n")
                elif cmd == "QUIT":
                    self.w("205 bye")
                    return
                else:
                    self.w("500 what")
    return Provider


TMDB_HITS = []


class FakeTMDB(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        TMDB_HITS.append((self.path, self.headers.get("Authorization", "")))
        if self.path.startswith("/find/tt0111161"):
            body = {"movie_results": [{"title": "Die Verurteilten", "original_title": "The Shawshank Redemption",
                                       "release_date": "1994-09-23"}], "tv_results": []}
        elif self.path.startswith("/tv/1399"):
            body = {"name": "Game of Thrones", "original_name": "Game of Thrones", "first_air_date": "2011-04-17"}
        else:
            body = {"movie_results": [], "tv_results": []}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class MultiServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = dict(os.environ)
        cls.p1 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_provider(1000))
        cls.p2 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_provider(500000))
        cls.p3 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_provider(700000, min_i=20))
        cls.tm = ThreadingHTTPServer(("127.0.0.1", 0), FakeTMDB)
        for s in (cls.p1, cls.p2, cls.p3, cls.tm):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        cls.tmp = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.p1, cls.p2, cls.p3, cls.tm):
            s.shutdown()
        os.environ.clear()
        os.environ.update(cls._env)
        from indexer import config
        importlib.reload(config)

    def setUp(self):
        self.db_path = os.path.join(self.tmp, f"{self._testMethodName}.db")
        self.env(NNTP_PORT=str(self.p1.server_address[1]))

    def env(self, **kw):
        os.environ.update(dict(
            NNTP_HOST="127.0.0.1", NNTP_USER="u", NNTP_PASS="p", NNTP_SSL="0",
            NNTP2_HOST="127.0.0.1", NNTP2_PORT=str(self.p2.server_address[1]), NNTP2_USER="u",
            NNTP2_PASS="p", NNTP2_SSL="0", DB_PATH=self.db_path, GROUPS=",".join(GROUPS),
            XOVER_BLOCK="4", BACKFILL_ARTICLES="10", SCAN_CONNECTIONS="2", MIN_SIZE_MB="0",
            OBFUSKATE_GROUPS="none", DEEP_SPLIT="1", SPLIT_OVERLAP_SECS="3600", TMDB_API_KEY="",
        ), **kw)
        from indexer import config
        importlib.reload(config)
        from indexer import db, scan, backfill, tmdb, api, status, nightly  # noqa
        for m in (db, scan, backfill, tmdb, api, status, nightly):  # nightly zuletzt (bindet die anderen)
            importlib.reload(m)
        nightly._sleep = lambda s: None
        scan._retry_sleep = lambda s: None  # nur die Retry-Pausen des Scans – NICHT time.sleep global
        backfill._pause = lambda s: None     # Backoff/Zweiter-Durchgang-Pause im Test überspringen
        self.config, self.db, self.scan, self.backfill, self.tmdb, self.api, self.status = \
            config, db, scan, backfill, tmdb, api, status
        self.nightly = nightly

    def sql(self, q, *a):
        c = sqlite3.connect(self.db_path)
        try:
            return c.execute(q, a).fetchall()
        finally:
            c.close()

    # ---------- 1. der gefährliche Fall ----------
    def test_primary_down_never_writes_foreign_numbers(self):
        self.scan.run()  # erst normal, primär
        before = dict(self.sql("SELECT grp, last_article FROM state"))
        self.assertTrue(all(1000 <= v < 1000 + N for v in before.values()), before)
        # Primärserver "fällt aus" (Port ohne Server), Zweitserver läuft
        dead = socketserver.TCPServer(("127.0.0.1", 0), socketserver.BaseRequestHandler)
        dead_port = dead.server_address[1]
        dead.server_close()
        self.env(NNTP_PORT=str(dead_port))
        with self.assertRaises(self.scan.ServerUnavailable):
            self.scan.run()
        self.assertEqual(dict(self.sql("SELECT grp, last_article FROM state")), before,
                         "state darf keine Nummern des Zweitservers bekommen")
        # Tiefen-Lauf ohne Primärserver: Gruppen des Zweitservers ohne Startpunkt werden übersprungen
        self.backfill.deep_night_portion(10)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM bf_done")[0][0], 0)

    # ---------- 2. verteilter Tiefen-Backfill ----------
    def test_deep_split_across_providers_complete_and_no_duplicates(self):
        mapping = self.backfill.assign(list(GROUPS))
        self.assertTrue(mapping["alt.binaries.g1"]["primary"])
        self.assertFalse(mapping["alt.binaries.g2"]["primary"])
        self.scan.run()  # Live-Fenster: letzte 10 Artikel je Gruppe, primär
        self.assertEqual(self.sql("SELECT COUNT(*) FROM articles")[0][0], 20)
        for _ in range(4):  # 4 Nächte à 12 Artikel tiefer -> Gruppenanfang erreicht
            self.backfill.deep_night_portion(12)
        for g in GROUPS:
            n = self.sql("SELECT COUNT(DISTINCT message_id) FROM articles WHERE grp=?", g)[0][0]
            self.assertEqual(n, N, f"{g}: lückenlos alle {N} Artikel")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM articles")[0][0], 2 * N, "keine Duplikate")
        keys = [k for k, in self.sql("SELECT k FROM bf_done")]
        p2key = f"127.0.0.1:{self.p2.server_address[1]}"
        g2 = [k for k in keys if "alt.binaries.g2" in k]
        on_p2 = [k for k in g2 if k.startswith(p2key + "|")]
        self.assertTrue(len(on_p2) >= len(g2) - 1, g2)
        # höchstens EIN Primär-Block für g2: die Überlappung beim Gruppenanfang (Übergabe zurück)
        self.assertTrue(all(int(k.rsplit(":", 1)[1]) < 1000 + 2 * 4 for k in g2 if not k.startswith(p2key)), g2)
        self.assertTrue(all(500000 <= int(k.rsplit(":", 1)[1]) < 500000 + N for k in on_p2),
                        "Zweitserver-Blöcke tragen Zweitserver-Nummern")
        g1 = [k for k in keys if "alt.binaries.g1" in k]
        self.assertTrue(g1 and all(k.startswith("alt.binaries.g1:") for k in g1), g1)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM deep_plan WHERE done=0")[0][0], 0)
        self.assertIn(("alt.binaries.g2", p2key), self.sql("SELECT grp, srv FROM deep_floor"))

    # ---------- 2b. Zweitserver mit kürzerer Retention ----------
    def test_secondary_short_retention_hands_back_to_primary(self):
        self.env(NNTP2_PORT=str(self.p3.server_address[1]))  # hat nur Artikel 20..39
        self.scan.run()
        for _ in range(6):
            self.backfill.deep_night_portion(8)
        got = sorted(int(m.split("-")[1].split("@")[0]) for m, in
                     self.sql("SELECT message_id FROM articles WHERE grp='alt.binaries.g2'"))
        self.assertEqual(got, list(range(N)), "Primärserver übernimmt, wo der Zweitserver endet")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM articles")[0][0], 2 * N, "keine Duplikate")

    # ---------- 2c. Einmal-Backfill: Neustart, zeitliche Teilung, Retention ----------
    def ids(self, g):
        return sorted(int(m.split("-")[1].split("@")[0]) for m, in
                      self.sql("SELECT message_id FROM articles WHERE grp=?", g))

    def test_restart_respects_old_unaligned_markers(self):
        self.scan.run()
        c = sqlite3.connect(self.db_path)  # alte Marken mit verschobener Blockgrenze (deckt 1001..1012)
        c.executemany("INSERT INTO bf_done(k) VALUES(?)", [("alt.binaries.g1:%d" % p,) for p in (1001, 1005, 1009)])
        c.commit(); c.close()
        self.backfill.run(days=2, groups=["alt.binaries.g1"])
        got = self.ids("alt.binaries.g1")
        self.assertEqual(sorted(set(range(N)) - set(got)), list(range(4, 12)),
                         "voll abgedeckte Blöcke werden übersprungen, Ränder neu gelesen – keine Lücke außerhalb")
        before = self.sql("SELECT COUNT(*) FROM bf_done")[0][0]
        self.backfill.run(days=1.9, groups=["alt.binaries.g1"])  # Planstart verschoben (späterer Neustart)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM bf_done")[0][0], before, "nichts doppelt gescannt")

    def test_backfill_time_split_uses_both_providers(self):
        self.scan.run()
        self.backfill.run(days=2, split=True, chunk=8)
        p2key = f"127.0.0.1:{self.p2.server_address[1]}"
        for g in GROUPS:
            self.assertEqual(self.ids(g), list(range(N)), f"{g}: lückenlos")
            keys = [k for k, in self.sql("SELECT k FROM bf_done WHERE k LIKE ?", f"%{g}:%")]
            self.assertTrue(any(k.startswith(p2key + "|") for k in keys), f"{g}: Zweitserver hat mitgearbeitet")
            self.assertTrue(any(k.startswith(g + ":") for k in keys), f"{g}: Primärserver hat mitgearbeitet")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM articles")[0][0], 2 * N, "keine Duplikate")
        floors = dict(self.sql("SELECT grp, srv FROM deep_floor"))
        self.assertEqual(set(floors.values()), {p2key}, "Nacht-Lauf setzt auf dem Zweitserver unten fort")

    def test_backfill_newest_first(self):
        self.scan.run()
        order, orig = [], self.backfill._scan_task
        def spy(conn, nntp, srv, grp, start, end, tag):
            order.append((srv["primary"], start))
            return orig(conn, nntp, srv, grp, start, end, tag)
        self.backfill._scan_task = spy
        c = sqlite3.connect(self.db_path)  # schon erledigter Block mittendrin -> zwei offene Bereiche
        c.execute("INSERT INTO bf_done(k) VALUES('alt.binaries.g1:1024')")
        c.commit(); c.close()
        self.env_connections(1)
        self.backfill.run(days=2, groups=["alt.binaries.g1"], split=True, share=0.5, chunk=4)
        for primary in (True, False):
            got = [s for p, s in order if p is primary]
            self.assertTrue(len(got) >= 3, order)
            self.assertEqual(got, sorted(got, reverse=True), "neueste Artikel zuerst")
        self.assertEqual(sorted(set(range(N)) - set(self.ids("alt.binaries.g1"))), list(range(24, 28)),
                         "sonst lückenlos (24 bis 27 galten schon als erledigt)")

    def env_connections(self, n):
        """Ein Worker je Server, damit die Reihenfolge eindeutig ist."""
        old = self.config.SCAN_CONNECTIONS, self.config.NNTP2_CONNECTIONS
        self.config.SCAN_CONNECTIONS = self.config.NNTP2_CONNECTIONS = n
        self.addCleanup(lambda: (setattr(self.config, "SCAN_CONNECTIONS", old[0]),
                                 setattr(self.config, "NNTP2_CONNECTIONS", old[1])))

    def test_share_one_moves_all_open_work_to_secondary(self):
        """Wie live: Primär hat einen Teil erledigt, dann 'alles Offene + weiter zurück' auf den Zweitserver."""
        self.scan.run()
        self.backfill.run(days=0.6, groups=["alt.binaries.g1"])  # primär erledigt die jüngsten ~14 h
        p_before = {k for k, in self.sql("SELECT k FROM bf_done WHERE k NOT LIKE '%|%'")}
        self.backfill.run(days=2, groups=["alt.binaries.g1"], split=True, share=1.0, chunk=8)
        p_after = {k for k, in self.sql("SELECT k FROM bf_done WHERE k NOT LIKE '%|%'")}
        self.assertLessEqual(len(p_after - p_before), 1, "höchstens ein Rand-Block noch primär")
        sec = [k for k, in self.sql("SELECT k FROM bf_done WHERE k LIKE '%|%'")]
        self.assertTrue(len(sec) >= 5, "der Rest lief auf dem Zweitserver")
        self.assertEqual(self.ids("alt.binaries.g1"), list(range(N)), "lückenlos")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM articles WHERE grp='alt.binaries.g1'")[0][0], N)

    def test_stale_run_closed_and_sigterm_recorded(self):
        self.scan.run()
        c = sqlite3.connect(self.db_path)  # Lauf, der per docker stop beendet wurde (kein Ende eingetragen)
        c.execute("INSERT INTO runs(job, started) VALUES('backfill', 1)"); c.commit(); c.close()
        self.backfill.run(days=1, groups=["alt.binaries.g1"])
        rows = self.sql("SELECT started, ok, info FROM runs ORDER BY id")
        self.assertEqual(rows[0][1:], (0, "nicht sauber beendet (Prozess gestoppt)"), "verwaister Eintrag geschlossen")
        self.assertEqual(rows[1][1], 1, "neuer Lauf ok")
        # Stopp-Signal während des Laufs -> abgebrochen, Exit 143
        orig = self.backfill._execute
        def stopped(*a, **k):
            self.backfill._on_sigterm(15, None)
            return True
        self.backfill._execute = stopped
        try:
            with self.assertRaises(SystemExit) as cm:
                self.backfill.run(days=2, groups=["alt.binaries.g2"])
        finally:
            self.backfill._execute = orig
        self.assertEqual(cm.exception.code, 143)
        last = self.sql("SELECT ok, info, finished IS NOT NULL FROM runs ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual((last[0], last[2]), (0, 1))
        self.assertIn("abgebrochen", last[1])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM runs WHERE finished IS NULL")[0][0], 0)

    def test_backfill_split_skipped_when_retention_too_short(self):
        self.env(NNTP2_PORT=str(self.p3.server_address[1]))  # nur Artikel 20..39
        self.scan.run()
        self.backfill.run(days=2, split=True, chunk=8)
        keys = [k for k, in self.sql("SELECT k FROM bf_done")]
        self.assertTrue(keys and all(not "|" in k for k in keys), "alles primär")
        for g in GROUPS:
            self.assertEqual(self.ids(g), list(range(N)))

    # ---------- Robustheit: Abbrüche, zweiter Durchgang, DB-Sperren ----------
    def _flaky_env(self, fail_times, num=1005):
        """Primärserver, der die Verbindung bei XOVER über Artikel `num` `fail_times`-mal kappt."""
        calls = {"n": 0}
        def flaky(a, b, _grp=None):
            # nur Block-Anfragen der Worker (XOVER_BLOCK=4), nicht die Datumssuche der Planung
            if b - a + 1 <= 4 and a <= num <= b and calls["n"] < fail_times:
                calls["n"] += 1
                return True
            return False
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_provider(1000, flaky=flaky))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.env(NNTP_PORT=str(srv.server_address[1]), SCAN_CONNECTIONS="1")
        self.scan.run()  # Live-Fenster 30..39, berührt 1005 nicht
        return calls

    def test_flaky_connection_recovers(self):
        calls = self._flaky_env(2)
        self.backfill.run(days=2, groups=["alt.binaries.g1"], chunk=8)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(self.ids("alt.binaries.g1"), list(range(N)), "nach 2 Abbrüchen trotzdem vollständig")
        self.assertEqual(self.sql("SELECT ok FROM runs ORDER BY id DESC LIMIT 1")[0][0], 1)

    def test_failed_section_retried_in_second_pass_worker_continues(self):
        calls = self._flaky_env(3)  # 3 Abbrüche = alle Versuche des ersten Durchgangs für diesen Abschnitt
        self.backfill.run(days=2, groups=["alt.binaries.g1"], chunk=8)  # EIN Worker (SCAN_CONNECTIONS=1)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(self.ids("alt.binaries.g1"), list(range(N)), "zweiter Durchgang holt den Abschnitt nach")

    def test_persistent_failure_rest_done_run_marked_failed(self):
        self._flaky_env(999)
        with self.assertRaises(self.scan.ServerUnavailable):
            self.backfill.run(days=2, groups=["alt.binaries.g1"], chunk=8)
        got = self.ids("alt.binaries.g1")
        self.assertNotIn(5, got, "der kaputte Abschnitt fehlt")
        self.assertTrue(set(range(10, N)) <= set(got), "der EINE Worker hat alle anderen Abschnitte erledigt")
        self.assertEqual(self.sql("SELECT ok FROM runs ORDER BY id DESC LIMIT 1")[0][0], 0)

    def test_db_lock_does_not_use_network_attempts(self):
        self.env(SCAN_CONNECTIONS="1")
        self.scan.run()
        orig = self.scan.Scanner.process
        state = {"n": 0}
        def locked_5_times(this, grp, rows):
            if state["n"] < 5:
                state["n"] += 1
                raise sqlite3.OperationalError("database is locked")
            return orig(this, grp, rows)
        self.scan.Scanner.process = locked_5_times
        try:
            self.backfill.run(days=2, groups=["alt.binaries.g1"])
        finally:
            self.scan.Scanner.process = orig
        self.assertEqual(state["n"], 5)
        self.assertEqual(self.ids("alt.binaries.g1"), list(range(N)), "5 Sperren > 3 Netzwerkversuche, trotzdem ok")

    # ---------- Robustheit: Planung ----------
    def _armed_provider(self, drop):
        """Primärserver; drop(grp, n) -> True kappt die n-te XOVER-Anfrage, sobald `armed`."""
        st = {"armed": False, "n": 0, "dropped": 0}
        def flaky(a, b, grp):
            if not st["armed"]:
                return False
            st["n"] += 1
            if drop(grp, st["n"]):
                st["dropped"] += 1
                return True
            return False
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_provider(1000, flaky=flaky))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.env(NNTP_PORT=str(srv.server_address[1]), SCAN_CONNECTIONS="1")
        self.scan.run()
        st["armed"] = True
        return st

    def test_planning_recovers_from_connection_drop(self):
        st = self._armed_provider(lambda grp, n: n <= 2)  # die ersten 2 Anfragen = Datumssuche der Planung
        self.backfill.run(days=2, groups=["alt.binaries.g1"], chunk=8)
        self.assertEqual(st["dropped"], 2)
        self.assertEqual(self.ids("alt.binaries.g1"), list(range(N)), "Planung wiederholt, Lauf vollständig")
        self.assertEqual(self.sql("SELECT ok FROM runs ORDER BY id DESC LIMIT 1")[0][0], 1)

    def test_planning_failure_skips_only_that_group(self):
        self._armed_provider(lambda grp, n: grp == "alt.binaries.g1")  # g1 dauerhaft kaputt
        with self.assertRaises(self.scan.ServerUnavailable):
            self.backfill.run(days=2, groups=["alt.binaries.g1", "alt.binaries.g2"], chunk=8)
        self.assertEqual(self.ids("alt.binaries.g2"), list(range(N)), "g2 trotzdem komplett")
        self.assertNotIn(5, self.ids("alt.binaries.g1"))
        ok, info = self.sql("SELECT ok, info FROM runs WHERE job='backfill' ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual(ok, 0)
        self.assertIn("nicht geplant: alt.binaries.g1", info)

    # ---------- Nacht-Lauf neben einem Backfill ----------
    def _hold(self, name):
        f = open(os.path.join(self.tmp, name), "w")
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX)
        self.addCleanup(f.close)
        return f

    def test_nightly_scans_while_backfill_holds_lock(self):
        self.env(NIGHTLY_WAIT_HOURS="0")
        heavy_calls = []
        self.nightly._heavy_steps = lambda: heavy_calls.append(1) or (0, "x")
        self._hold("nightly.lock")  # „Backfill läuft“
        self.assertEqual(self.nightly.run(), 0)
        self.assertEqual(len(self.sql("SELECT grp FROM state")), len(GROUPS), "neue Releases trotzdem gescannt")
        self.assertEqual(heavy_calls, [], "Prune/Deobfuskation/Tiefe nicht neben dem Backfill")
        ok, info = self.sql("SELECT ok, info FROM runs WHERE job='nightly'")[0]
        self.assertEqual(ok, 1)
        self.assertIn("Rest übersprungen", info)

    def test_nightly_waits_for_backfill_then_runs_rest(self):
        self.env(NIGHTLY_WAIT_HOURS="1")
        heavy_calls = []
        self.nightly._heavy_steps = lambda: heavy_calls.append(1) or (0, "Rest ok")
        lock = self._hold("nightly.lock")
        self.nightly._sleep = lambda s: lock.close()  # Backfill endet während der Wartezeit
        self.assertEqual(self.nightly.run(), 0)
        self.assertEqual(heavy_calls, [1])
        self.assertIn("auf Backfill gewartet", self.sql("SELECT info FROM runs WHERE job='nightly'")[0][0])

    # ---------- Beschädigte Datenbank ----------
    def _process_raises(self, exc):
        orig = self.scan.Scanner.process
        def boom(this, grp, rows):
            raise exc
        self.scan.Scanner.process = boom
        self.addCleanup(setattr, self.scan.Scanner, "process", orig)

    def test_backfill_stops_at_once_on_damaged_db(self):
        self.scan.run()
        self._process_raises(sqlite3.DatabaseError("database disk image is malformed"))
        with self.assertLogs("backfill", "ERROR") as logs, self.assertRaises(SystemExit) as e:
            self.backfill.run(days=2, groups=["alt.binaries.g1"], workers=1, chunk=4)
        self.assertEqual(e.exception.code, self.backfill.EXIT_DAMAGED)
        self.assertIn("Worker abgestürzt bei ('alt.binaries.g1'", logs.output[0], "sofort und mit Abschnitt gemeldet")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM bf_done")[0][0], 0, "kein weiterer Abschnitt")
        ok, info = self.sql("SELECT ok, info FROM runs WHERE job='backfill'")[0]
        self.assertEqual(ok, 0)
        self.assertIn("Datenbank beschädigt", info)

    def test_other_crash_keeps_remaining_workers(self):
        self.scan.run()
        orig, hit = self.scan.Scanner.process, []
        def once(this, grp, rows):
            if not hit:
                hit.append(1)
                raise ValueError("unerwartet")
            return orig(this, grp, rows)
        self.scan.Scanner.process = once
        self.addCleanup(setattr, self.scan.Scanner, "process", orig)
        with self.assertRaises(self.scan.ServerUnavailable):
            self.backfill.run(days=2, groups=["alt.binaries.g1"], chunk=8)
        self.assertEqual(self.ids("alt.binaries.g1"), list(range(N)), "Abschnitt im zweiten Durchgang nachgeholt")

    def test_scan_raises_on_damaged_db(self):
        self._process_raises(sqlite3.DatabaseError("database disk image is malformed"))
        with self.assertRaises(sqlite3.DatabaseError):
            self.scan.run()

    def test_damage_found_before_nightly_and_backfill(self):
        self.scan.run()
        self.assertIsNone(self.db.damage())
        c = sqlite3.connect(self.db_path)
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        root, size = c.execute("SELECT rootpage FROM sqlite_master WHERE name='sqlite_autoindex_articles_1'").fetchone()[0], \
            c.execute("PRAGMA page_size").fetchone()[0]
        c.close()
        with open(self.db_path, "r+b") as f:
            f.seek((root - 1) * size + 8)
            f.write(b"\xff" * 200)
        self.assertTrue(self.db.damage())
        before = self.sql("SELECT grp, last_article, updated FROM state")
        self.assertEqual(self.nightly.run(), 1)
        self.assertIn("Datenbank beschädigt", self.sql("SELECT info FROM runs WHERE job='nightly'")[0][0])
        self.assertEqual(self.sql("SELECT grp, last_article, updated FROM state"), before, "nichts gescannt")
        with self.assertRaises(SystemExit) as e:
            self.backfill.run(days=2)
        self.assertEqual(e.exception.code, self.backfill.EXIT_DAMAGED)

    # ---------- kleine Fixes ----------
    def test_quit_closes_socket_and_groups_command_works(self):
        import contextlib, io, sys
        from unittest import mock
        from indexer import groups
        importlib.reload(groups)
        n = self.scan.connect_to(self.config.primary())
        n.quit()
        self.assertEqual(n.sock.fileno(), -1, "Socket wirklich zu")
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["groups"]), contextlib.redirect_stdout(out):
            groups.main()
        self.assertIn("2/2 Gruppen vorhanden", out.getvalue())

    # ---------- Zwischen-Scan ----------
    def test_scan_time_budget_resumes_next_time(self):
        self.scan.run()
        last = dict(self.sql("SELECT grp, last_article FROM state"))
        c = sqlite3.connect(self.db_path)
        c.execute("UPDATE state SET last_article=last_article-8"); c.commit(); c.close()
        self.scan.run(max_seconds=1e-9)
        self.assertEqual({g: n + 8 for g, n in self.sql("SELECT grp, last_article FROM state")}, last, "Zeit um: kein Block")
        self.scan.run(max_seconds=60)
        self.assertEqual(dict(self.sql("SELECT grp, last_article FROM state")), last, "Rest nachgeholt")

    def test_interval_scan_runs_beside_backfill(self):
        self._hold("nightly.lock")  # „Backfill läuft“
        self.assertTrue(self.nightly.scan_new())
        self.assertEqual(len(self.sql("SELECT grp FROM state")), len(GROUPS), "neue Artikel geholt")

    def test_interval_scan_skipped_during_cleanup(self):
        seen = []
        self.nightly._heavy_steps = lambda: seen.append(self.nightly.scan_new()) or (0, "x")
        self.assertEqual(self.nightly.run(), 0)
        self.assertEqual(seen, [False], "kein Scan, solange Releases gelöscht werden")
        self.assertTrue(self.nightly.scan_new(), "danach wieder")

    def test_interval_scan_uses_fewer_connections(self):
        self.env(SCAN_CONNECTIONS="2", SCAN_INTERVAL_CONNECTIONS="1")
        self.addCleanup(os.environ.pop, "SCAN_INTERVAL_CONNECTIONS", None)
        used = []
        self.scan.run = lambda connections=None, max_seconds=None: used.append(connections)
        self.nightly.scan_new()
        self.env(SCAN_CONNECTIONS="2", SCAN_INTERVAL_CONNECTIONS="50")
        self.assertEqual((used, self.config.SCAN_INTERVAL_CONNECTIONS), ([1], 2), "nie mehr als SCAN_CONNECTIONS")

    def test_interval_loop_survives_errors_and_keeps_pace(self):
        from indexer import scheduler
        importlib.reload(scheduler)
        self.config.SCAN_INTERVAL_MIN = 60
        calls, waits = [], []
        def scan_new():
            calls.append(1)
            if len(calls) == 1:
                raise self.scan.ServerUnavailable("weg")
        self.nightly.scan_new = scan_new
        class Stop:
            def is_set(self):
                return len(calls) >= 3
            def wait(self, s):
                waits.append(s)
        scheduler.scan_loop(Stop())
        self.assertEqual(len(calls), 3, "läuft nach einem Fehler weiter")
        self.assertTrue(all(3590 < w <= 3600 for w in waits), waits)

    def test_runs_of_other_kind_not_closed(self):
        self.scan.run()
        c = sqlite3.connect(self.db_path)  # Nacht-Lauf, der GERADE parallel scannt
        c.execute("INSERT INTO runs(job, started) VALUES('nightly', 1)"); c.commit(); c.close()
        self.backfill.run(days=1, groups=["alt.binaries.g1"])
        self.assertEqual(self.sql("SELECT finished FROM runs WHERE job='nightly'")[0][0], None,
                         "Backfill schließt keinen laufenden Nacht-Lauf")

    def test_obfuscation_off_by_default(self):
        self.env(OBFUSKATE_GROUPS="")
        self.assertEqual(self.config.OBFUSKATE_GROUPS, (), "leer = aus")
        self.env(OBFUSKATE_GROUPS="a.b.tv.german")
        self.assertEqual(self.config.OBFUSKATE_GROUPS, ("alt.binaries.tv.german",))
        self.env(OBFUSKATE_GROUPS="none")

    def test_second_nightly_skipped(self):
        self._hold("scan.lock")
        self.assertEqual(self.nightly.run(), 1)
        self.assertIn("anderer Nacht-Lauf", self.sql("SELECT info FROM runs WHERE job='nightly'")[0][0])

    def test_scan_retries_db_lock(self):
        self.env(SCAN_CONNECTIONS="1")
        orig = self.scan.Scanner.process
        state = {"n": 0}
        def locked_3_times(this, grp, rows):
            if state["n"] < 3:
                state["n"] += 1
                raise sqlite3.OperationalError("database is locked")
            return orig(this, grp, rows)
        self.scan.Scanner.process = locked_3_times
        try:
            self.scan.run()
        finally:
            self.scan.Scanner.process = orig
        self.assertEqual(state["n"], 3)
        self.assertEqual(len(self.sql("SELECT grp FROM state")), len(GROUPS), "alle Gruppen trotz Sperren gescannt")

    # ---------- 3. abgebrochene Portion wird nachgeholt ----------
    def test_unfinished_portion_is_retried(self):
        self.scan.run()
        orig = self.backfill._execute
        self.backfill._execute = lambda tasks, wf, prefix: False  # Nacht bricht ab, nichts gescannt
        self.backfill.deep_night_portion(12)
        self.backfill._execute = orig
        self.assertGreater(self.sql("SELECT COUNT(*) FROM deep_plan WHERE done=0")[0][0], 0)
        self.backfill.deep_night_portion(12)  # nächste Nacht: alte Portion + neue
        self.assertEqual(self.sql("SELECT COUNT(*) FROM deep_plan WHERE done=0")[0][0], 0)
        # erste Portion startet am Live-Stand (überlappt das Live-Fenster, wie bisher):
        # Artikel 15..39 = 25 – die abgebrochene Portion (27..38) ist nachgeholt, nichts fehlt
        for g in GROUPS:
            got = sorted(int(m.split("-")[1].split("@")[0]) for m, in
                         self.sql("SELECT message_id FROM articles WHERE grp=?", g))
            # Blöcke sind auf Vielfache von XOVER_BLOCK ausgerichtet -> evtl. etwas tiefer als 15
            self.assertLessEqual(got[0], 15, g)
            self.assertEqual(got, list(range(got[0], N)), f"{g}: lückenlos")

    # ---------- 4. TMDB ----------
    def _releases(self):
        c = self.db.connect(self.db_path)
        for i, (t, cat) in enumerate((("Die.Verurteilten.1994.German.DL.1080p.BluRay-GRP", 2040),
                                      ("The.Shawshank.Redemption.1994.German.DL.720p-XY", 2040),
                                      ("Game.of.Thrones.S01E01.German.DL.1080p-ABC", 5040),
                                      ("Ganz.Anderer.Film.2020.German.1080p-ZZ", 2040))):
            se = self.db.normalize.season_episode(t) if hasattr(self.db, "normalize") else (None, None)
            from indexer import normalize
            s, e = normalize.season_episode(t)
            c.execute("INSERT INTO releases(rkey,title,title_compact,title_words,grp,category,season,episode,"
                      "posted,added,size,complete) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"r{i}", t, normalize.compact(t), normalize.title_words(t), "g", cat, s, e,
                       1_700_000_000 + i, 0, 10**9, 1.0))
        c.commit()
        self.api._local.db = c
        return c

    def titles(self, params, **kw):
        rows, total, _ = self.api.search(params, **kw)
        return sorted(r["title"] for r in rows)

    def test_tmdb_id_search(self):
        self.env(TMDB_API_KEY="eyJtest.token.v4")
        self.tmdb.BASE = f"http://127.0.0.1:{self.tm.server_address[1]}"
        self._releases()
        TMDB_HITS.clear()
        both = ["Die.Verurteilten.1994.German.DL.1080p.BluRay-GRP", "The.Shawshank.Redemption.1994.German.DL.720p-XY"]
        self.assertEqual(self.titles({"imdbid": "0111161"}, movie=True), both, "deutscher + Originaltitel")
        self.assertEqual(TMDB_HITS[0][1], "Bearer eyJtest.token.v4")
        self.assertIn("language=de-DE", TMDB_HITS[0][0])
        self.titles({"imdbid": "tt0111161"}, movie=True)
        self.assertEqual(len(TMDB_HITS), 1, "zweite Anfrage aus dem Cache")
        self.assertEqual(self.titles({"tmdbid": "1399", "season": "1", "ep": "1"}, tv=True),
                         ["Game.of.Thrones.S01E01.German.DL.1080p-ABC"])
        self.assertEqual(self.titles({"imdbid": "9999999"}, movie=True), [], "unbekannte ID: nichts")
        # q + ID: q bleibt gültig, TMDB-Titel kommen dazu
        self.assertEqual(self.titles({"q": "ganz anderer", "imdbid": "0111161"}, movie=True),
                         sorted(both + ["Ganz.Anderer.Film.2020.German.1080p-ZZ"]))
        self.assertIn("imdbid", self.api.caps_xml())
        del self.api._local.db

    def test_id_search_without_key_returns_nothing(self):
        self._releases()
        self.assertEqual(self.titles({"imdbid": "0111161"}, movie=True), [],
                         "ohne TMDB lieber nichts als die neuesten 100")
        self.assertEqual(len(self.titles({}, movie=True)), 4, "RSS ohne Parameter wie bisher")
        self.assertNotIn("imdbid", self.api.caps_xml())
        del self.api._local.db

    # ---------- 5. kleine Fixes ----------
    def test_unparseable_date_uses_neighbour(self):
        rows = [(1, "s", "f", "Mon, 01 Jan 2024 10:00:00 +0000", "<a>", 1),
                (2, "s", "f", "kaputt", "<b>", 1),
                (3, "s", "f", "Mon, 01 Jan 2024 12:00:00 +0000", "<c>", 1)]
        d = self.scan._block_dates(rows)
        self.assertEqual(d[1], d[0], "Nachbar statt 'jetzt'")
        self.assertEqual(self.scan._block_dates([(1, "s", "f", "x", "<a>", 1)])[0] > time.time() - 5, True)

    def test_no_old_pseudos_and_dashboard_matches_api(self):
        self.env(OBFUSKATE_GROUPS="alt.binaries.g1", OBFUSKATE_TTL_DAYS="3")
        c = self.db.connect(self.db_path, autocommit=True)
        sc = self.scan.Scanner(c, None)
        old, new = formatdate(time.time() - 10 * 86400), formatdate(time.time())
        rows = [(1, 'a8f3k2j1h4 [1/2] - "a8f3k2j1h4.part1.rar" yEnc (1/5)', "o@x", old, "<old@x>", 500000),
                (2, 'b9g4l3k2i5 [1/2] - "b9g4l3k2i5.part1.rar" yEnc (1/5)', "o@x", new, "<new@x>", 500000)]
        c.execute("BEGIN IMMEDIATE")
        sc.process("alt.binaries.g1", rows)
        c.execute("COMMIT")
        mids = {m for m, in self.sql("SELECT message_id FROM articles")}
        self.assertNotIn("old@x", mids, "Pseudo älter als TTL wird nicht angelegt")
        self.assertIn("new@x", mids)
        self._releases()
        d = self.status.data()
        card = next(x for x in d["cards"] if x["k"].startswith("Abrufbar"))
        api_total = self.api.search({})[1]
        self.assertEqual(int(card["v"].replace(".", "")), api_total)
        self.assertIn("1 unbenannt", card["s"])
        del self.api._local.db


if __name__ == "__main__":
    unittest.main()

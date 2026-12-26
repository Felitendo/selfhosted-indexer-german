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


def make_provider(offset, min_i=0):
    """min_i > 0: kürzere Retention – nur Artikel ab Index min_i vorhanden."""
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
        from indexer import db, scan, backfill, tmdb, api, status  # noqa
        for m in (db, scan, backfill, tmdb, api, status):
            importlib.reload(m)
        scan.time.sleep = lambda s: None  # Retry-Pausen im Test überspringen
        self.config, self.db, self.scan, self.backfill, self.tmdb, self.api, self.status = \
            config, db, scan, backfill, tmdb, api, status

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

    def test_backfill_split_skipped_when_retention_too_short(self):
        self.env(NNTP2_PORT=str(self.p3.server_address[1]))  # nur Artikel 20..39
        self.scan.run()
        self.backfill.run(days=2, split=True, chunk=8)
        keys = [k for k, in self.sql("SELECT k FROM bf_done")]
        self.assertTrue(keys and all(not "|" in k for k in keys), "alles primär")
        for g in GROUPS:
            self.assertEqual(self.ids(g), list(range(N)))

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

"""Folgenerkennung (E03 ohne Staffel, Mehrfachfolgen), TMDB-Titelvarianten, Verfügbarkeitsprüfung.

python3 -m unittest tests.test_features -v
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_stat_server(gone):
    class S(socketserver.StreamRequestHandler):
        def w(self, s):
            self.wfile.write(s.encode() + b"\r\n")

        def handle(self):
            self.w("200 ready")
            for raw in self.rfile:
                cmd, _, arg = raw.decode().strip().partition(" ")
                cmd = cmd.upper()
                if cmd == "AUTHINFO":
                    self.w("381 pass" if arg.upper().startswith("USER") else "281 ok")
                elif cmd == "STAT":
                    self.w("430 no such article" if arg.strip("<>") in gone else f"223 0 {arg}")
                elif cmd == "QUIT":
                    self.w("205 bye")
                    return
                else:
                    self.w("500 what")
    return S


TMDB_LOG = []


class FakeTMDB(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        TMDB_LOG.append(self.path)
        from urllib.parse import parse_qs, urlparse
        qs = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        if self.path.startswith("/search/movie"):
            body = {"results": [] if qs.get("query", "").lower() != "revenge" else [
                {"id": 777, "title": "Revenge of the Nerds", "original_title": "Revenge of the Nerds", "release_date": "2026-03-01"},
                {"id": 1620334, "title": "Revenge", "original_title": "Zemsta", "release_date": "2026-12-23"},
                {"id": 555, "title": "Revenge", "original_title": "Revenge", "release_date": "1990-02-16"}]}
        elif self.path.startswith("/search/tv"):
            body = {"results": [{"id": 1739, "name": "According to Jim", "original_name": "According to Jim",
                                 "first_air_date": "2001-10-03"}] if qs.get("query", "").lower() == "according to jim" else []}
        elif self.path.startswith("/movie/1620334/alternative_titles"):
            body = {"titles": []}
        elif self.path.startswith("/movie/1620334"):
            body = {"id": 1620334, "title": "Süße Rache", "original_title": "Zemsta", "release_date": "2026-12-23"}
        elif self.path.startswith("/tv/1739/alternative_titles"):
            body = {"results": [{"iso_3166_1": "AT", "title": "Jim hat immer Recht"}]}
        elif self.path.startswith("/tv/1739"):
            body = {"id": 1739, "name": "Immer wieder Jim", "original_name": "According to Jim", "first_air_date": "2001-10-03"}
        elif self.path.startswith("/find/tt0305357"):
            body = {"movie_results": [{"id": 9471, "title": "3 Engel für Charlie - Volle Power",
                                       "original_title": "Charlie's Angels: Full Throttle", "release_date": "2003-06-27"}]}
        elif self.path.startswith("/movie/9471/alternative_titles"):
            body = {"titles": [{"iso_3166_1": "FR", "title": "Charlie et ses drôles de dames"},
                               {"iso_3166_1": "US", "title": "Charlie's Angels II: Full Throttle"},
                               {"iso_3166_1": "DE", "title": "Drei Engel für Charlie - Volle Power"},
                               {"iso_3166_1": "DE", "title": "3 Engel für Charlie - Volle Power"}]}
        else:
            body = {"movie_results": [], "tv_results": []}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Features(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = dict(os.environ)
        cls.s1 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_stat_server({"m2", "m3", "m4", "x1"}))
        cls.s2 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), make_stat_server({"m3", "m4"}))
        cls.tm = ThreadingHTTPServer(("127.0.0.1", 0), FakeTMDB)
        for s in (cls.s1, cls.s2, cls.tm):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        cls.tmp = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.s1, cls.s2, cls.tm):
            s.shutdown()
        os.environ.clear()
        os.environ.update(cls._env)
        from indexer import config
        importlib.reload(config)

    def setUp(self):
        self.db_path = os.path.join(self.tmp, f"{self._testMethodName}.db")
        os.environ.update(NNTP_HOST="127.0.0.1", NNTP_PORT=str(self.s1.server_address[1]), NNTP_USER="u",
                          NNTP_PASS="p", NNTP_SSL="0", NNTP2_HOST="127.0.0.1", NNTP2_PORT=str(self.s2.server_address[1]),
                          NNTP2_USER="u", NNTP2_PASS="p", NNTP2_SSL="0", DB_PATH=self.db_path, MIN_SIZE_MB="0",
                          TMDB_API_KEY="eyJtest", API_KEY="")
        from indexer import config
        importlib.reload(config)
        from indexer import db, normalize, tmdb, api, avail, status  # noqa
        for m in (db, normalize, tmdb, api, avail, status):
            importlib.reload(m)
        tmdb.BASE = f"http://127.0.0.1:{self.tm.server_address[1]}"
        self.db, self.normalize, self.api, self.avail, self.status = db, normalize, api, avail, status
        self.conn = db.connect()
        api._local.db = self.conn

    def tearDown(self):
        del self.api._local.db
        self.conn.close()

    def add(self, title, arts=(), rkey=None):
        n = self.normalize
        s, e, end = n.episode_info(title)
        cur = self.conn.execute(
            "INSERT INTO releases(rkey,title,title_compact,title_words,grp,category,season,episode,episode_end,parse_v,"
            "posted,added,size,complete,files) VALUES(?,?,?,?,'g',?,?,?,?,2,?,0,1000000000,1.0,1)",
            (rkey or title, title, n.compact(title), n.title_words(title), n.category(title, s, e), s, e, end,
             int(time.time())))
        for i, (mid, fk) in enumerate(arts):
            self.conn.execute("INSERT INTO articles(release_id,message_id,grp,file_key,part,total,bytes,posted)"
                              " VALUES(?,?,'g',?,?,10,1000,0)", (cur.lastrowid, mid, fk, i + 1))
        self.conn.commit()
        return cur.lastrowid

    def titles(self, params, **kw):
        return sorted(r["title"] for r in self.api.search(params, **kw)[0])

    # ---------- Folgen ----------
    def test_episode_parsing(self):
        e = self.normalize.episode_info
        self.assertEqual(e("Show.S01E01E02.German"), (1, 1, 2))
        self.assertEqual(e("Show.S01E01-E03.German"), (1, 1, 3))
        self.assertEqual(e("Show.S02E05-07.German"), (2, 5, 7))
        self.assertEqual(e("Show.S01E01-720p.German"), (1, 1, 1), "-720p ist keine Folge")
        self.assertEqual(e("Sklaverei.E03.Slavery.German.DOKU"), (None, 3, 3))
        self.assertEqual(e("Doku.Folge.12.German"), (None, 12, 12))
        self.assertEqual(e("Show.S03.German"), (3, None, None))
        for t in ("Film.2023.German.E-AC3.1080p", "Film.HEVC.E10bit.German", "Film.2023.German.DL.1080p"):
            self.assertEqual(e(t), (None, None, None), t)
        self.assertEqual(self.normalize.category("Sklaverei.E03.German.1080p", None, 3), 5040, "Folge -> TV")

    def test_tvsearch_with_episodes_without_season_and_ranges(self):
        self.add("Sklaverei.E03.Slavery.German.DOKU.1080p.WEB")
        self.add("Andere.Doku.E03.German.720p")
        self.add("Die.Show.S01E01-E03.German.720p.WEB")
        self.add("Die.Show.S01E05.German.720p.WEB")
        self.assertEqual(self.titles({"q": "sklaverei", "season": "1", "ep": "3"}, tv=True),
                         ["Sklaverei.E03.Slavery.German.DOKU.1080p.WEB"], "Titel bekannt: Folge ohne Staffel zählt")
        self.assertEqual(self.titles({"season": "1", "ep": "3"}, tv=True), ["Die.Show.S01E01-E03.German.720p.WEB"],
                         "ohne Titel keine Folgen ohne Staffel (sonst jede E03-Doku)")
        self.assertEqual(self.titles({"q": "die show", "season": "1", "ep": "2"}, tv=True),
                         ["Die.Show.S01E01-E03.German.720p.WEB"], "Mehrfachfolge deckt E02 ab")
        self.assertIn("Sklaverei.E03.Slavery.German.DOKU.1080p.WEB", self.titles({"q": "sklaverei", "cat": "5000"}, tv=True))

    def test_reparse_updates_old_rows(self):
        cur = self.conn.execute(
            "INSERT INTO releases(rkey,title,title_compact,title_words,grp,category,posted,added,parse_v)"
            " VALUES('old','Doku.E07.German.720p','dokue07german720p','|doku|e07|german|720p|','g',2040,0,0,0)")
        self.conn.commit()
        self.db.reparse(self.db.connect())  # beim Start bzw. im Nacht-Lauf
        row = self.conn.execute("SELECT season, episode, episode_end, category, parse_v FROM releases WHERE id=?",
                                (cur.lastrowid,)).fetchone()
        self.assertEqual(tuple(row), (None, 7, 7, 5040, 2))

    # ---------- TMDB-Varianten ----------
    def test_tmdb_alternative_titles(self):
        TMDB_LOG.clear()
        self.add("Drei.Engel.fuer.Charlie.Volle.Power.2003.German.DL.1080p.BluRay")
        self.add("Charlie.et.ses.droles.de.dames.2003.MULTi.1080p")
        got = self.titles({"imdbid": "0305357"}, movie=True)
        self.assertEqual(got, ["Drei.Engel.fuer.Charlie.Volle.Power.2003.German.DL.1080p.BluRay"],
                         "deutsche Variante gefunden, französische nicht abgefragt")
        res = self.api.tmdb.resolve(self.conn, "movie", {"imdbid": "0305357"})
        self.assertEqual(res["titles"], ["3 Engel für Charlie - Volle Power", "Charlie's Angels: Full Throttle",
                                         "Drei Engel für Charlie - Volle Power", "Charlie's Angels II: Full Throttle"],
                         "DE vor US, Duplikat und FR raus")
        self.assertEqual(sum("alternative_titles" in p for p in TMDB_LOG), 1, "danach aus dem Cache")

    # ---------- Freitext über TMDB übersetzen (AIOStreams schickt nur Titel + Jahr) ----------
    def test_free_text_translated_via_tmdb(self):
        TMDB_LOG.clear()
        self.add("suesse.rache.2026.german.dl.2160p.web.h265-sauerkraut")
        self.add("Suesse.Rache.1999.German.DVDRip")       # anderes Jahr: nicht mitnehmen
        self.add("Immer.wieder.Jim.S07E04.Friede.ohne.Worte.German.Dubbed")
        self.assertEqual(self.titles({"q": "revenge 2026"}, movie=True),
                         ["suesse.rache.2026.german.dl.2160p.web.h265-sauerkraut"])
        self.assertEqual(self.titles({"q": "revenge 2026"}), ["suesse.rache.2026.german.dl.2160p.web.h265-sauerkraut"],
                         "t=search mit Jahr am Ende -> als Film nachgeschlagen")
        alts = self.api.tmdb.query_titles(self.conn, "movie", "revenge 2026")
        self.assertEqual(alts, ["Süße Rache 2026", "Zemsta 2026"], "nur exakter Titel + passendes Jahr (nicht Nerds, nicht 1990)")
        n = len(TMDB_LOG)
        self.titles({"q": "revenge 2026"}, movie=True)
        self.assertEqual(len(TMDB_LOG), n, "zweite Anfrage komplett aus dem Cache")
        self.assertEqual(self.titles({"q": "According to Jim", "season": "7", "ep": "4"}, tv=True),
                         ["Immer.wieder.Jim.S07E04.Friede.ohne.Worte.German.Dubbed"])
        self.assertEqual(self.titles({"q": "voellig unbekannt 2026"}, movie=True), [], "ohne TMDB-Treffer wie bisher")
        os.environ["TMDB_API_KEY"] = ""
        from indexer import config
        importlib.reload(config)
        self.assertEqual(self.api.tmdb.query_titles(self.conn, "movie", "revenge 2026"), [], "ohne Key nichts")

    def test_search_fast_while_db_write_locked(self):
        """Regression: ein Backfill hält die Schreibsperre -> die Suche darf nicht warten."""
        self.add("suesse.rache.2026.german.dl.2160p.web.h265-sauerkraut")
        c = self.conn.execute("INSERT INTO releases(rkey,title,title_compact,title_words,grp,category,posted,added,parse_v)"
                              " VALUES('alt','Neu.E05.German','neue05german','|neu|e05|german|','g',2000,0,0,0)")
        self.conn.commit()
        lock = sqlite3.connect(self.db_path, timeout=1)
        lock.execute("BEGIN IMMEDIATE")  # wie ein schreibender Backfill
        try:
            self.api._local.db = self.db.connect(migrate=False)
            t0 = time.time()
            got = self.titles({"q": "revenge 2026"}, movie=True)  # TMDB-Übersetzung, Cache-Schreiben gesperrt
            self.assertLess(time.time() - t0, 2.0, "Suche wartet nicht auf die Schreibsperre")
            self.assertEqual(got, ["suesse.rache.2026.german.dl.2160p.web.h265-sauerkraut"])
        finally:
            lock.rollback()
            lock.close()

    # ---------- Verfügbarkeit ----------
    def test_availability_check_hides_broken(self):
        arts = lambda pre: [(f"{pre}{i}", f"film.part{i}.rar") for i in range(1, 6)] + [(f"{pre}p", "film.par2")]
        broken = self.add("Kaputt.2024.German.1080p", [(m.replace("k", "m"), f) for m, f in arts("k")], rkey="k")
        saved = self.add("Gerettet.2024.German.1080p", [("x1", "a.part1.rar"), ("ok2", "a.part2.rar")], rkey="s")
        fine = self.add("Heil.2024.German.1080p", [("h1", "b.rar"), ("h2", "b.rar")], rkey="h")
        checked, hidden = self.avail.run(check_all=True)
        self.assertEqual((checked, hidden), (3, 1))
        rows = {r[0]: (r[1], r[2]) for r in self.conn.execute("SELECT id, avail_samples, avail_missing FROM releases")}
        self.assertEqual(rows[broken], (5, 2), "m3+m4 auf beiden Servern weg; par2 nicht als Stichprobe")
        self.assertEqual(rows[saved][1], 0, "x1 fehlt nur primär – Zweitserver hat es")
        self.assertEqual(rows[fine][1], 0)
        visible = self.titles({})
        self.assertNotIn("Kaputt.2024.German.1080p", visible)
        self.assertIn("Gerettet.2024.German.1080p", visible)
        card = next(c for c in self.status.data()["cards"] if c["k"].startswith("Abrufbar"))
        self.assertIn("1 beim Provider weg (3 geprüft)", card["s"])
        self.assertEqual(self.avail.run(), (0, 0), "nicht fällig bis AVAIL_RECHECK_DAYS")

    def test_availability_no_verdict_when_server_down(self):
        rid = self.add("Egal.2024.German.1080p", [("m3", "c.rar"), ("m4", "c.rar")], rkey="e")
        os.environ["NNTP2_PORT"] = "1"  # Zweitserver nicht erreichbar
        from indexer import config
        importlib.reload(config)
        self.avail.run(check_all=True)
        self.assertIsNone(self.conn.execute("SELECT avail_missing FROM releases WHERE id=?", (rid,)).fetchone()[0],
                          "kein Urteil, solange ein Server nicht antwortet")


if __name__ == "__main__":
    unittest.main()

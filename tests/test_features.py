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
        de = qs.get("language", "").startswith("de")
        lion = {"der könig der löwen", "der koenig der loewen", "the lion king"}
        if self.path.startswith("/search/movie") and qs.get("query", "").lower() in lion:
            body = {"results": [
                {"id": 8587, "title": "Der König der Löwen" if de else "The Lion King",
                 "original_title": "The Lion King", "release_date": "1994-06-23"},
                {"id": 420818, "title": "Der König der Löwen" if de else "The Lion King",
                 "original_title": "The Lion King", "release_date": "2019-07-12"}]}
        elif self.path.startswith("/search/movie"):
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
        elif self.path.startswith("/find/tt0110357") or self.path.startswith("/movie/8587?"):
            m = {"id": 8587, "title": "Der König der Löwen", "original_title": "The Lion King",
                 "release_date": "1994-06-23"}
            body = {"movie_results": [m]} if self.path.startswith("/find") else m
        elif self.path.startswith("/movie/8587/alternative_titles"):
            body = {"titles": [{"iso_3166_1": "AT", "title": "Der Konig der Lowen"}]}
        elif self.path.startswith("/find/75926"):
            body = {"tv_results": [{"id": 1739, "name": "Immer wieder Jim", "original_name": "According to Jim",
                                    "first_air_date": "2001-10-03"}]}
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

    # ---------- Titelsprachen: Abnahmetests (deutscher UND englischer Titel, ein Werk) ----------
    def _lion(self):
        keep = ["Der.Koenig.der.Loewen.1994.German.1080p.BluRay.x264-GRP",
                "The.Lion.King.1994.German.DL.1080p.BluRay.x264-GRP",
                "Der.Konig.der.Lowen.1994.German.720p.BluRay.x264-GRP"]
        for t in keep:
            self.add(t)
        self.add("Der.Koenig.der.Loewen.2019.German.DL.2160p.WEB.h265-GRP")   # Remake
        self.add("The.Lion.King.2019.German.1080p.WEB.h264-GRP")              # Remake
        return sorted(keep)

    def test_title_languages_one_work(self):
        keep = self._lion()
        self.assertEqual(self.titles({"imdbid": "0110357"}, movie=True), keep, "1: ID findet DE+EN-Titel, kein Remake")
        self.assertEqual(self.titles({"imdbid": "tt0110357"}, movie=True), keep, "IMDb mit und ohne tt")
        self.assertEqual(self.titles({"q": "The Lion King 1994"}, movie=True), keep, "2: englischer Titel")
        self.assertEqual(self.titles({"q": "Der König der Löwen 1994"}, movie=True), keep, "3: deutscher Titel")
        self.assertEqual(self.titles({"q": "Der Koenig der Loewen 1994"}, movie=True), keep, "4: Umschrift ae/oe")
        self.assertEqual(self.titles({"q": "The Lion King", "year": "1994"}, movie=True), keep, "year-Parameter")
        self.assertEqual(self.titles({"q": "Der König der Löwen 1994"}), keep, "t=search mit Jahr")

    def test_search_without_year(self):
        self._lion()
        self.add("Immer.wieder.Jim.S07E04.Friede.ohne.Worte.German.Dubbed")
        self.add("Immer.wieder.Jim.S07E05.German.Dubbed")
        self.add("suesse.rache.2026.german.dl.2160p.web.h265-sauerkraut")
        self.assertEqual(self.titles({"q": "According to Jim"}),
                         ["Immer.wieder.Jim.S07E04.Friede.ohne.Worte.German.Dubbed", "Immer.wieder.Jim.S07E05.German.Dubbed"],
                         "eindeutig bei TMDB -> übersetzt")
        self.assertEqual(self.titles({"q": "revenge"}), [], "mehrdeutig (3 Filme 'Revenge') -> nicht raten")
        self.assertEqual(self.titles({"q": "The Lion King"}),
                         ["The.Lion.King.1994.German.DL.1080p.BluRay.x264-GRP", "The.Lion.King.2019.German.1080p.WEB.h264-GRP"],
                         "mehrdeutig (1994+2019): nur wörtlich, keine Übersetzung")
        self.assertEqual(self.titles({"q": "According to Jim S07E04"}),
                         ["Immer.wieder.Jim.S07E04.Friede.ohne.Worte.German.Dubbed"], "Titel + SxxEyy -> Serie mit Filter")

    def test_tvdb_and_date_episodes(self):
        self.add("Immer.wieder.Jim.S07E04.Friede.ohne.Worte.German.Dubbed")
        self.add("According.to.Jim.S07E04.German.DL.720p.WEB.h264")
        self.add("According.to.Jim.S07E05.German.DL.720p.WEB.h264")
        self.assertEqual(self.titles({"tvdbid": "75926", "season": "7", "ep": "4"}, tv=True),
                         ["According.to.Jim.S07E04.German.DL.720p.WEB.h264",
                          "Immer.wieder.Jim.S07E04.Friede.ohne.Worte.German.Dubbed"], "10: DE- und EN-Serientitel")
        self.add("Late.Night.Show.2026.12.24.German.720p.WEB.h264")
        self.add("Late.Night.Show.2026.12.23.German.720p.WEB.h264")
        self.assertEqual(self.titles({"q": "Late Night Show", "season": "2026", "ep": "12/24"}, tv=True),
                         ["Late.Night.Show.2026.12.24.German.720p.WEB.h264"], "Datums-Serie season=YYYY&ep=MM/DD")

    def test_umlaut_spellings_all_directions(self):
        self.add("Hellboy.Animated.Schwert.der.Stuerme.German.ML.2006.PAL.DVDR")
        self.add("Weihnachts Zeit - Du bist mein schönstes Geschenk - German")
        self.add("Der.Konig.der.Lowen.1994.German.720p")
        self.add("Blue.Beetle.2023.German.DL.1080p")
        self.add("Andere.Serie.2023.German.1080p.BluRay")
        for q, want in (("schwert der stürme", 1), ("schwert der stuerme", 1), ("schwert der sturme", 1),
                        ("mein schönstes", 1), ("mein schoenstes", 1), ("mein schonstes", 1),
                        ("der koenig der loewen", 1), ("der könig der löwen", 1), ("der konig der lowen", 1)):
            self.assertEqual(len(self.titles({"q": q})), want, q)
        self.assertEqual(self.titles({"q": "blue"}), ["Blue.Beetle.2023.German.DL.1080p"], "blue findet kein BluRay")
        for use_fts in (True, False):
            sql, args = self.api._text_clause("schwert der sturme", use_fts)
            hits = self.conn.execute(f"SELECT COUNT(*) FROM releases WHERE {sql}", args).fetchone()[0]
            self.assertEqual(hits, 1, f"mit und ohne FTS (use_fts={use_fts})")

    def test_title_variants(self):
        self.add("Tom.und.Jerry.Der.Film.2021.German.720p")
        self.add("Tom.and.Jerry.2021.German.DL.1080p")
        self.assertEqual(len(self.titles({"q": "Tom & Jerry 2021"}, movie=True)), 2, "& -> und / and")
        v = self.normalize.title_variants("Blue Michael")
        self.assertEqual(v, ["Blue Michael"], "ae/ue nie zu Umlauten zurück")

    def test_reversed_names(self):
        self.add("llafelahw .2026.german.dl.1080p.web.h264-wvf")
        self.add("ennos eid dnu aralk 2026.GERMAN.DL.1080p.WEB.H264-MGE")
        self.add("newöl red ginök red .1994.german.1080p.web.h264-wvf")
        self.add("Live.2003.German.1080p.WEB.h264-GRP")
        self.add("Anna.2019.German.1080p.WEB.h264-GRP")
        whale = ["whalefall.2026.german.dl.1080p.web.h264-wvf"]
        self.assertEqual(self.titles({"q": "Whalefall 2026"}), whale, "wieder vorwärts, Rest unverändert")
        self.assertEqual(self.titles({"q": "Whalefall", "year": "2026"}, movie=True), whale)
        self.assertEqual(self.titles({"q": "Whalefall"}), whale, "ohne Jahr")
        self.assertEqual(self.titles({"q": "Whalefall 2019"}), [], "falsches Jahr")
        self.assertEqual(self.titles({"q": "Whale 2026"}), [], "nur der ganze Name zählt")
        self.assertEqual(self.titles({"q": "Klara und die Sonne 2026"}),
                         ["klara.und.die.sonne.2026.GERMAN.DL.1080p.WEB.H264-MGE"])
        self.assertEqual(self.titles({"imdbid": "0110357"}, movie=True),
                         ["der.könig.der.löwen.1994.german.1080p.web.h264-wvf"], "per ID, mit Umlauten")
        self.assertEqual(self.titles({"q": "Evil"}), [], "kurzer Titel ohne Jahr: nicht 'Live'")
        self.assertEqual(self.titles({"q": "Live 2003"}), ["Live.2003.German.1080p.WEB.h264-GRP"])
        self.assertEqual(self.titles({"q": "Anna 2019"}), ["Anna.2019.German.1080p.WEB.h264-GRP"], "Palindrom bleibt")
        self.db.has_fts = lambda conn: False
        self.assertEqual(self.titles({"q": "Whalefall 2026"}), whale, "auch ohne Volltextindex")

    def test_group_prefix(self):
        self.add("sundry-der.koenig.der.loewen.german.dl.2160p.web.h265")
        self.add("Der.Koenig.der.Loewen.German.1080p.WEB.h264-GRP")
        self.add("sundry-der.koenig.der.loewen.2.german.2160p.web.h265")
        self.add("mini-max.s01e01.german.720p.web.h264")
        lion, undated = "der.koenig.der.loewen.german.dl.2160p.web.h265", "Der.Koenig.der.Loewen.German.1080p.WEB.h264-GRP"
        found = self.titles({"imdbid": "0110357"}, movie=True)
        self.assertIn(lion, found)
        self.assertIn(undated, found, "Vorsatz-Treffer allein: Versuch ohne Jahr läuft trotzdem")
        dated = "Der.Koenig.der.Loewen.1994.German.1080p.BluRay.x264-GRP"
        self.add(dated)
        self.assertEqual(self.titles({"imdbid": "0110357"}, movie=True), [dated, lion],
                         "auch neben Treffern mit Jahr, aber kein anderer Teil")
        self.assertEqual(self.titles({"q": "mini max"}), ["mini-max.s01e01.german.720p.web.h264"], "echter Titel bleibt")

    def test_language_attributes(self):
        L = self.normalize.languages
        self.assertEqual(L("Film.2020.1080p.WEB-DL.x264-GRP"), ([], []), "6: WEB-DL ist kein Dual Language")
        self.assertEqual(L("Film.2020.German.Subbed.1080p.WEB.x264-GRP"), ([], ["German"]), "8: nur Untertitel")
        self.assertEqual(L("Criminal.Minds.S06E17.german.sub.HDTV.XviD"), ([], ["German"]))
        self.assertEqual(L("Film.2020.German.DL.1080p.WEB.x264-GRP"), (["German"], []), "9: zweite Sprache ohne Beleg weg")
        self.assertEqual(L("Film.2020.German.DL.Subbed.1080p"), (["German"], ["German"]))
        self.assertEqual(L("Cry.Wolf.German.2005.720p.BluRay"), (["German"], []), "Sprache VOR dem Jahr zählt")
        self.add("Film.2020.German.Subbed.1080p.WEB.x264-GRP")
        rows = self.api.search({"q": "Film 2020"})[0]
        xml = self.api.rss_xml(rows, 1, 0, "http://x", "")
        self.assertIn('name="subs" value="German"', xml)
        self.assertNotIn('name="language"', xml)

    def test_caps_lists_year(self):
        self.assertIn('supportedParams="q,imdbid,tmdbid,year"', self.api.caps_xml())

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

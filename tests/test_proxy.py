"""Aggregator-Proxy: Fake-Upstreams (inkl. 429, Timeout, Newznab-Fehler) + eigene DB.

python3 -m unittest tests.test_proxy -v
"""
import importlib
import os
import tempfile
import threading
import time
import unittest
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

NS = "http://www.newznab.com/DTD/2010/feeds/attributes/"
NOW = time.time()

A_ITEMS = [  # (titel, id, alter in h)
    ("Der.Film.2023.German.DL.1080p.BluRay.x264-GRP", "a1", 1),
    ("Der.Film.2023.German.DL.1080p.WEB.h264-ABC", "a2", 2),
    ("Der.Film.2023.German.DL.1080p.BluRay.x265-XYZ", "a3", 3),   # 3. Mal 1080p -> Cap
    ("Der.Film.2023.German.DL.2160p.WEB.h265-GRP", "a4", 4),
    ("Der.Film.2023.MULTi.720p.BluRay.x264-FR", "a5", 5),         # MULTI
    ("Der.Film.2023.1080p.BluRay.x264-ENG", "a6", 6),             # ohne Sprache
    ("Der.Film.2023.FRENCH.1080p.BluRay.x264-FR", "a7", 7),       # andere Sprache
]
B_ITEMS = [
    ("Der.Film.2023.German.DL.1080p.BluRay.x264-GRP", "b1", 1),   # Duplikat von a1
    ("Noch.Ein.Film.2022.German.720p.WEB.h264-B", "b2", 8),
]


def rss(items):
    body = "".join(
        f"<item><title>{t}</title><guid isPermaLink=\"false\">{i}</guid>"
        f"<link>http://upstream/api?t=get&amp;id={i}&amp;apikey=SECRET</link>"
        f"<pubDate>{formatdate(NOW - h * 3600)}</pubDate><category>Movies &gt; HD</category>"
        f"<enclosure url=\"http://upstream/getnzb/{i}\" length=\"5000000000\" type=\"application/x-nzb\"/>"
        f"<newznab:attr name=\"category\" value=\"2040\"/><newznab:attr name=\"size\" value=\"5000000000\"/>"
        f"<newznab:attr name=\"grabs\" value=\"12\"/>"
        f"<newznab:attr name=\"comments\" value=\"https://upstream.example/details/{i}\"/>"
        f"<newznab:attr name=\"coverurl\" value=\"https://upstream.example/covers/{i}.jpg\"/>"
        f"<newznab:attr name=\"guid\" value=\"0123456789abcdef0123456789abcdef\"/>"
        f"<newznab:attr name=\"imdbid\" value=\"0111161\"/></item>" for t, i, h in items)
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:newznab="' + NS + '">'
            f"<channel><title>up</title>{body}</channel></rss>").encode()


def make_upstream(mode, items=()):
    log = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            log.append(q)
            if mode == "429":
                self.send_response(429); self.end_headers(); return
            if mode == "slow":
                time.sleep(2.5)
            if mode == "error":
                body = b'<?xml version="1.0"?><error code="100" description="Incorrect user credentials"/>'
            elif q.get("t") == "get":
                body = f'<?xml version="1.0"?><nzb><file subject="{q.get("id")}"/></nzb>'.encode()
            else:
                body = rss(items)
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            if q.get("t") == "get":
                self.send_header("Content-Disposition", f'attachment; filename="{q.get("id")}.nzb"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, log


class Proxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = dict(os.environ)
        cls.ups = {}
        for name, mode, items in (("A", "ok", A_ITEMS), ("B", "ok", B_ITEMS), ("C", "429", ()),
                                  ("D", "slow", A_ITEMS), ("E", "error", ())):
            cls.ups[name] = make_upstream(mode, items)
        cls.tmp = tempfile.mkdtemp()
        upline = ";".join(f"{n}|http://127.0.0.1:{s.server_address[1]}|key{n}" for n, (s, _l) in cls.ups.items())
        os.environ.update(DB_PATH=os.path.join(cls.tmp, "p.db"), PROXY_UPSTREAMS=upline, PROXY_TIMEOUT="1",
                          API_KEY="secret", PROXY_API_KEY="", MIN_SIZE_MB="0", TMDB_API_KEY="",
                          PROXY_KEEP_UNKNOWN="0", PROXY_MAX_PER_TITLE="2", NNTP_HOST="x", NNTP2_HOST="")
        cls.reload()
        from indexer import normalize
        c = cls.db.connect()
        t = "Eigener.Film.2021.German.1080p.WEB-SELF"
        c.execute("INSERT INTO releases(rkey,title,title_compact,title_words,grp,category,posted,added,size,complete,files)"
                  " VALUES('s1',?,?,?,'alt.binaries.test',2040,?,0,4000000000,1.0,1)",
                  (t, normalize.compact(t), normalize.title_words(t), int(NOW - 3600 * 9)))
        rid = c.execute("SELECT id FROM releases WHERE rkey='s1'").fetchone()[0]
        c.execute("INSERT INTO articles(release_id,message_id,grp,file_key,part,total,bytes,posted)"
                  " VALUES(?,'self1@x','alt.binaries.test','eigener.rar',1,1,4000000000,?)", (rid, int(NOW)))
        c.commit()
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), cls.proxy.Handler)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.http.server_address[1]}"

    @classmethod
    def reload(cls):
        from indexer import config
        importlib.reload(config)
        from indexer import db, tmdb, api, proxy  # noqa
        for m in (db, tmdb, api, proxy):
            importlib.reload(m)
        cls.db, cls.api, cls.proxy = db, api, proxy

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        for s, _l in cls.ups.values():
            s.shutdown()
        os.environ.clear()
        os.environ.update(cls._env)
        from indexer import config
        importlib.reload(config)

    def get(self, qs):
        with urllib.request.urlopen(f"{self.base}/api?{qs}") as r:
            return r.read(), dict(r.headers)

    def items(self, qs):
        body, hdr = self.get(qs)
        root = ET.fromstring(body)
        out = []
        for i in root.iter("item"):
            attrs = {a.get("name"): a.get("value") for a in i.findall(f"{{{NS}}}attr")}
            out.append((i.find("title").text, attrs.get("indexer"), i.find("link").text))
        return out, body.decode(), hdr

    def test_merge_filter_dedup_cap_and_resilience(self):
        self.proxy._cool.clear()
        got, body, hdr = self.items("t=movie&q=film&apikey=secret")
        titles = [t for t, _s, _l in got]
        self.assertEqual(titles[:5], [  # deutsch zuerst (neueste zuerst), dann MULTI
            "Der.Film.2023.German.DL.1080p.BluRay.x264-GRP", "Der.Film.2023.German.DL.1080p.WEB.h264-ABC",
            "Der.Film.2023.German.DL.2160p.WEB.h265-GRP", "Noch.Ein.Film.2022.German.720p.WEB.h264-B",
            "Eigener.Film.2021.German.1080p.WEB-SELF"])
        self.assertEqual(titles[5:], ["Der.Film.2023.MULTi.720p.BluRay.x264-FR"])
        self.assertNotIn("Der.Film.2023.German.DL.1080p.BluRay.x265-XYZ", titles, "Cap 2 je Titel+Auflösung")
        self.assertNotIn("Der.Film.2023.FRENCH.1080p.BluRay.x264-FR", titles, "andere Sprache raus")
        self.assertNotIn("Der.Film.2023.1080p.BluRay.x264-ENG", titles, "ohne Sprache raus (Standard)")
        self.assertEqual(titles.count("Der.Film.2023.German.DL.1080p.BluRay.x264-GRP"), 1, "Duplikat")
        self.assertEqual(dict((t, s) for t, s, _l in got)["Der.Film.2023.German.DL.1080p.BluRay.x264-GRP"], "A",
                         "Duplikat kommt aus dem höher priorisierten Upstream")
        skipped = hdr.get("X-Proxy-Skipped", "")
        for frag in ("C:HTTP 429", "D:", "E:Newznab-Fehler 100"):
            self.assertIn(frag, skipped)
        self.assertEqual(body.count("xmlns:newznab"), 1, "Namespace genau einmal")
        self.assertIn('name="imdbid" value="0111161"', body, "erlaubte Attribute bleiben")
        for secret in ("keyA", "keyB", "SECRET", f"127.0.0.1:{self.ups['A'][0].server_address[1]}",
                       "upstream.example", "0123456789abcdef0123456789abcdef", "comments", "coverurl"):
            self.assertNotIn(secret, body, "Upstream-Keys/URLs bleiben intern")
        q = self.ups["A"][1][-1]
        self.assertEqual((q["t"], q["q"], q["apikey"]), ("movie", "film", "keyA"))
        # 429 -> 60 s Pause, ohne den Upstream erneut zu fragen
        n429 = len(self.ups["C"][1])
        _g, _b, hdr = self.items("t=movie&q=film&apikey=secret")
        self.assertEqual(len(self.ups["C"][1]), n429)
        self.assertIn("C:pausiert nach 429", hdr.get("X-Proxy-Skipped", ""))

    def test_id_passthrough_and_get(self):
        got, _b, _h = self.items("t=movie&imdbid=0111161&apikey=secret")
        self.assertEqual(self.ups["A"][1][-1].get("imdbid"), "0111161", "IDs gehen an die Upstreams")
        link = next(l for t, s, l in got if s == "A")
        with urllib.request.urlopen(link) as r:
            nzb, ctype = r.read(), r.headers["Content-Type"]
        self.assertIn(b"<nzb>", nzb)
        self.assertIn("x-nzb", ctype)
        q = self.ups["A"][1][-1]
        self.assertEqual((q["t"], q["id"], q["apikey"]), ("get", "a1", "keyA"), "Durchgriff mit internem Key")
        # eigene DB: NZB direkt aus der DB
        got, _b, _h = self.items("t=movie&q=eigener&apikey=secret")
        link = next(l for t, s, l in got if s == "self")
        with urllib.request.urlopen(link) as r:
            self.assertIn(b"self1@x", r.read())

    def test_own_complete_release_wins_duplicates(self):
        from indexer import normalize, config
        c = self.db.connect()
        for rkey, t, comp in (("d1", "Der.Film.2023.German.DL.1080p.BluRay.x264-GRP", 1.0),     # = a1/b1, vollständig
                              ("d2", "Der.Film.2023.German.DL.1080p.WEB.h264-ABC", 0.95)):     # = a2, nur 95 %
            c.execute("INSERT INTO releases(rkey,title,title_compact,title_words,grp,category,posted,added,size,complete,files)"
                      " VALUES(?,?,?,?,'g',2040,?,0,4000000000,?,1)",
                      (rkey, t.lower(), normalize.compact(t), normalize.title_words(t), int(NOW - 3600), comp))
        c.commit()
        try:
            self.proxy._cool.clear()
            src = {t.lower(): s for t, s, _l in self.items("t=movie&q=film&apikey=secret")[0]}
            self.assertEqual(src["der.film.2023.german.dl.1080p.bluray.x264-grp"], "self", "eigenes 100%-Release gewinnt")
            self.assertEqual(src["der.film.2023.german.dl.1080p.web.h264-abc"], "A", "95 % reicht nicht -> Upstream bleibt")
            self.assertEqual(sum(1 for t in src if t == "der.film.2023.german.dl.1080p.bluray.x264-grp"), 1, "weiterhin nur einmal")
            os.environ["PROXY_PREFER_SELF"] = "0"
            importlib.reload(config)
            self.proxy._cool.clear()
            src = {t.lower(): s for t, s, _l in self.items("t=movie&q=film&apikey=secret")[0]}
            self.assertEqual(src["der.film.2023.german.dl.1080p.bluray.x264-grp"], "A", "abschaltbar")
        finally:
            os.environ["PROXY_PREFER_SELF"] = "1"
            importlib.reload(config)
            c.execute("DELETE FROM releases WHERE rkey IN ('d1','d2')")
            c.commit()
            c.close()

    def test_auth_caps_and_unknown_option(self):
        body, _h = self.get("t=movie&q=film")
        self.assertIn(b'code="100"', body)
        body, _h = self.get("t=caps")
        self.assertIn(b"imdbid", body)
        os.environ.update(PROXY_KEEP_UNKNOWN="1", PROXY_MAX_PER_TITLE="5")  # Cap hoch: nur die Option prüfen
        from indexer import config
        importlib.reload(config)
        try:
            self.proxy._cool.clear()
            titles = [t for t, _s, _l in self.items("t=movie&q=film&apikey=secret")[0]]
            self.assertEqual(titles[-1], "Der.Film.2023.1080p.BluRay.x264-ENG", "unbekannt zuletzt")
        finally:
            os.environ.update(PROXY_KEEP_UNKNOWN="0", PROXY_MAX_PER_TITLE="2")
            importlib.reload(config)

    def test_language_and_title_key(self):
        L, K = self.proxy.language, self.proxy.title_key
        self.assertEqual(L("Dan.in.Real.Life.2007.MULTi.1080p"), "multi", "'Dan' ist kein Sprachtag")
        self.assertEqual(L("Serie.S01E01.GERMAN.DUBBED.720p"), "de")
        self.assertEqual(L("Film.2020.iTA.1080p"), "foreign")
        self.assertEqual(K("Die.Serie.S02E03.German.1080p.WEB-X"), ("dieseries02e03", "1080p"))
        self.assertEqual(K("Der.Film.2023.German.DL.720p-Y"), ("derfilm2023", "720p"))


if __name__ == "__main__":
    unittest.main()

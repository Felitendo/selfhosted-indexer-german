"""End-to-End-Test mit Fake-NNTP-Server (ohne TLS): scan -> api -> getnzb -> prune.

python3 -m unittest tests.test_e2e -v
"""
import os
import socketserver
import tempfile
import threading
import time
import unittest
import zlib
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import formatdate

OLD = formatdate(time.time() - 3 * 86400)
NEW = formatdate(time.time())

ARTICLES = {
    "alt.binaries.test": [
        # num, subject, from, date, msgid, bytes
        (1, 'Der.Film.2023.German.DL.1080p-GRP [1/2] - "Der.Film.2023.German.DL.1080p-GRP.part1.rar" yEnc (1/2)', "p@x", OLD, "<a1@x>", 700000),
        (2, 'Der.Film.2023.German.DL.1080p-GRP [1/2] - "Der.Film.2023.German.DL.1080p-GRP.part1.rar" yEnc (2/2)', "p@x", OLD, "<a2@x>", 700000),
        (3, 'Der.Film.2023.German.DL.1080p-GRP [2/2] - "Der.Film.2023.German.DL.1080p-GRP.par2" yEnc (1/1)', "p@x", OLD, "<a3@x>", 1000),
        (4, '[ Die.Serie.S01E02.German.720p.WEB-ABC ] - "x.r00" yEnc (1/1)', "q@x", NEW, "<b1@x>", 5000),
        (5, '[ Die.Serie.S01E03.German.720p.WEB-ABC ] - "y.r00" yEnc (1/1)', "q@x", NEW, "<c1@x>", 5000),
        (6, 'English.Movie.2023.1080p - "e.rar" yEnc (1/1)', "r@x", NEW, "<d1@x>", 5000),
        (7, 'Alt.Film.2001.German.XviD - "alt.rar" yEnc (1/1)', "s@x", OLD, "<gone@x>", 5000),
        (8, 'aGVsbG8gd29ybGQgdGhpcyBpcyBqdW5rZ2VybWFu yEnc (1/1)', "t@x", NEW, "<j1@x>", 5000),
        # Fix A: kurze Query-Tokens duerfen keine Substrings treffen ("ray" vs "Bluray")
        (9, 'Bluray.Sammlung.German.1080p-GRP - "blu.rar" yEnc (1/2)', "b@x", NEW, "<bl1@x>", 900000),
        (10, 'Bluray.Sammlung.German.1080p-GRP - "blu.rar" yEnc (2/2)', "b@x", NEW, "<bl2@x>", 900000),
        # Obfuskierte Posts (kein lesbarer Titel) -> unbenannte Pseudos
        (13, 'h4xYencPar2 [01/03] - "h4xY.par2" yEnc (1/1)', "o@x", NEW, "<obf1@x>", 500000),
        (14, 'h4xYencPar2 [02/03] - "h4xY.part01.rar" yEnc (1/1)', "o@x", NEW, "<obf2@x>", 5000000),
        (15, 'h4xYencPar2 [03/03] - "h4xY.part02.rar" yEnc (1/1)', "o@x", NEW, "<obf3@x>", 5000000),
        # Fix B: XOVER ohne Bytes-Feld (bytes=0) - Release muss trotzdem sichtbar sein
        (11, 'Ohne.Groesse.2021.German.1080p-NO - "og.rar" yEnc (1/2)', "n@x", NEW, "<og1@x>", 0),
        (12, 'Ohne.Groesse.2021.German.1080p-NO - "og.rar" yEnc (2/2)', "n@x", NEW, "<og2@x>", 0),
    ],
    # Cross-Post: gleiche Message-IDs wie oben + ein zusätzliches Release
    "alt.binaries.test2": [
        (1, 'Der.Film.2023.German.DL.1080p-GRP [1/2] - "Der.Film.2023.German.DL.1080p-GRP.part1.rar" yEnc (1/2)', "p@x", OLD, "<a1@x>", 700000),
        (2, 'Noch.Ein.Film.2022.German.1080p-XY - "n.rar" yEnc (1/1)', "u@x", NEW, "<n1@x>", 9000),
        # Fix A: kurze Query-Tokens duerfen keine Substrings treffen ("ray" vs "Bluray")
        (9, 'Bluray.Sammlung.German.1080p-GRP - "blu.rar" yEnc (1/2)', "b@x", NEW, "<bl1@x>", 900000),
        (10, 'Bluray.Sammlung.German.1080p-GRP - "blu.rar" yEnc (2/2)', "b@x", NEW, "<bl2@x>", 900000),
        # Obfuskierte Posts (kein lesbarer Titel) -> unbenannte Pseudos
        (13, 'h4xYencPar2 [01/03] - "h4xY.par2" yEnc (1/1)', "o@x", NEW, "<obf1@x>", 500000),
        (14, 'h4xYencPar2 [02/03] - "h4xY.part01.rar" yEnc (1/1)', "o@x", NEW, "<obf2@x>", 5000000),
        (15, 'h4xYencPar2 [03/03] - "h4xY.part02.rar" yEnc (1/1)', "o@x", NEW, "<obf3@x>", 5000000),
        # Fix B: XOVER ohne Bytes-Feld (bytes=0) - Release muss trotzdem sichtbar sein
        (11, 'Ohne.Groesse.2021.German.1080p-NO - "og.rar" yEnc (1/2)', "n@x", NEW, "<og1@x>", 0),
        (12, 'Ohne.Groesse.2021.German.1080p-NO - "og.rar" yEnc (2/2)', "n@x", NEW, "<og2@x>", 0),
        # Bruchstück: 1 von 10 Segmenten, 1 von 3 Dateien -> muss ausgeblendet werden
        (3, '[1/3] - "Kaputt.Film.2020.German.1080p-XX.part1.rar" yEnc (1/10)', "k@x", NEW, "<k1@x>", 9000),
    ],
}
GONE = {"gone@x"}
# Body-Sammlung: msgid -> yEnc-kodierter Body (PAR2 oder NFO)
import struct as _struct


def _yenc(data):
    out = bytearray()
    for b in data:
        v = (b + 42) & 0xFF
        if v in (0x00, 0x0A, 0x0D, 0x3D):
            out.append(0x3D)
            v = (v + 64) & 0xFF
        out.append(v)
    return bytes(out)


def _par2(names):
    # echte PAR2-Struktur: Magic(8) Length(8) PacketMD5(16) RecoverySetID(16) Typ(16) Body
    # FileDesc-Body: FileID(16) FileMD5(16) Hash16k(16) Size(8) -> Name NUL-terminiert (Offset 120 im Paket)
    data = bytearray()
    for fn in names:
        name = fn.encode() + b"\x00"
        bodyd = b"\x11" * 16 + b"\x22" * 16 + b"\x33" * 16 + _struct.pack("<Q", 1000) + name
        ln = 64 + len(bodyd)
        pkt = bytearray(b"PAR2\0PKT" + _struct.pack("<Q", ln) + b"\x00" * 16
                        + b"\x00" * 16 + b"PAR 2.0\0FileDesc" + bodyd)
        data += pkt
    return bytes(data)


def _nfo(title):
    return title.encode() + b"\r\n\r\nImportanter Text\r\n"


PAR2_BODIES = {
    "obf1@x": b"=ybegin part=1 total=1 name=h4xY.par2\r\n" + _yenc(_par2(["Top.Secret.2024.GERMAN.1080p.WEB.h264-GRP.mkv", "top.nfo"])) + b"\r\n=yend size=100\r\n",
    "nfo1@x": b"=ybegin part=1 total=1 name=z9k.nfo\r\n" + _yenc(_nfo("Klartext.NFO.Titel.German.2020")) + b"\r\n=yend size=50\r\n",
}


BASE_T = time.time() - 12 * 86400  # Artikel n ist (12 - n) Tage alt


class FakeNNTP(socketserver.StreamRequestHandler):
    def w(self, s):
        self.wfile.write(s.encode() + b"\r\n")

    def handle(self):
        self.w("200 fake ready")
        grp = None
        gz = False
        for raw in self.rfile:
            line = raw.decode().strip()
            cmd, _, arg = line.partition(" ")
            cmd = cmd.upper()
            if cmd == "AUTHINFO":
                self.w("381 pass" if arg.upper().startswith("USER") else "281 ok")
            elif cmd == "GROUP":
                if arg not in ARTICLES:
                    self.w("411 no such group")
                    continue
                grp = ARTICLES[arg]
                nums = [a[0] for a in grp]
                self.w(f"211 {len(grp)} {min(nums)} {max(nums)} {arg}")
            elif cmd == "XFEATURE":
                gz = True
                self.w("290 Feature Enabled")
            elif cmd == "XOVER":
                a, b = (int(v) for v in arg.split("-"))
                body = "".join(f"{n}\t{s}\t{f}\t{formatdate(BASE_T + n * 86400)}\t{m}\t\t{by}\t10\r\n"
                               for n, s, f, d, m, by in grp if a <= n <= b)
                if not body:
                    self.w("420 no articles")  # Zahlen vom Typ -32000..-1 sind >= first ungueltig? Nein: 0 ist gueltig
                    continue
                if gz:
                    self.w("224 overview [COMPRESS=GZIP]")
                    self.wfile.write(zlib.compress((body + ".\r\n").encode()))
                else:
                    self.w("224 overview")
                    self.wfile.write(body.encode() + b".\r\n")
            elif cmd == "BODY":
                mid = arg.strip("<>")
                if mid in PAR2_BODIES:
                    body = PAR2_BODIES[mid]
                    self.w("222 body follows")
                    self.wfile.write(body)
                    self.wfile.write(b".\r\n")
                else:
                    self.w("430 no such article")
            elif cmd in ("HEAD", "STAT"):
                if arg.strip("<>") in GONE:
                    self.w("430 no such article")
                else:
                    self.w(f"221 0 {arg}" if cmd == "HEAD" else f"223 0 {arg}")
                    if cmd == "HEAD":
                        self.w("Subject: x")
                        self.w("..dotted")
                        self.w(".")
            elif cmd == "QUIT":
                self.w("205 bye")
                return
            else:
                self.w("500 what")


class LenientNNTP(FakeNNTP):
    """Sekundaer-Server: meldet alles als vorhanden (nie 430)."""
    def handle(self):
        self.w("200 lenient ready")
        grp = None
        for raw in self.rfile:
            line = raw.decode().strip()
            cmd, _, arg = line.partition(" ")
            cmd = cmd.upper()
            if cmd == "AUTHINFO":
                self.w("281 ok")
            elif cmd == "QUIT":
                self.w("205 bye"); return
            else:
                self.w("223 0 <x>")  # STAT: alles da


class E2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nntp = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeNNTP)
        threading.Thread(target=cls.nntp.serve_forever, daemon=True).start()
        cls.nntp2 = socketserver.ThreadingTCPServer(("127.0.0.1", 0), LenientNNTP)
        threading.Thread(target=cls.nntp2.serve_forever, daemon=True).start()
        cls.tmp = tempfile.mkdtemp()
        os.environ.update(
            NNTP_HOST="127.0.0.1", NNTP_PORT=str(cls.nntp.server_address[1]), NNTP_USER="u", NNTP_PASS="p",
            NNTP_SSL="0", NNTP2_HOST="127.0.0.1", NNTP2_PORT=str(cls.nntp2.server_address[1]), NNTP2_USER="u", NNTP2_PASS="p", NNTP2_SSL="0", DB_PATH=os.path.join(cls.tmp, "t.db"), GROUPS="alt.binaries.test,a.b.test2,alt.binaries.missing", OBFUSKATE_GROUPS="alt.binaries.test", SCAN_CONNECTIONS="3", MIN_SIZE_MB="0",
            XOVER_BLOCK="3", BACKFILL_ARTICLES="20", LISTEN_PORT="0", API_KEY="secret",
        )
        import importlib

        from indexer import config
        importlib.reload(config)
        from indexer import api, backfill, db, deobfuskate, nightly, prune, scan  # noqa
        for m in (db, scan, prune, nightly, backfill, deobfuskate, api):
            importlib.reload(m)
        cls.api, cls.scan, cls.prune, cls.backfill, cls.deobfuskate = api, scan, prune, backfill, deobfuskate
        from http.server import ThreadingHTTPServer
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.http.server_address[1]}"

    def get(self, qs):
        with urllib.request.urlopen(f"{self.base}/api?{qs.replace(' ', '+')}") as r:
            return r.read().decode()

    def scan_state(self):
        import sqlite3
        c = sqlite3.connect(os.environ["DB_PATH"])
        v = dict(c.execute("SELECT grp, last_article FROM state"))
        c.close()
        return v

    def attr(self, qs, name):
        root = ET.fromstring(self.get(qs))
        ns = {"n": "http://www.newznab.com/DTD/2010/feeds/attributes/"}
        for i in root.iter("item"):
            for a in i.findall("n:attr", ns):
                if a.get("name") == name:
                    return a.get("value")
        raise AssertionError("attr nicht gefunden")

    def items(self, qs):
        root = ET.fromstring(self.get(qs))
        return [i.find("title").text for i in root.iter("item")]

    def test_all(self):
        self.scan.run()
        # Inkrement: zweiter Lauf darf nichts doppelt machen
        self.scan.run()
        self.assertIn("<caps>", self.get("t=caps"))
        self.assertIn('code="100"', self.get("t=search&q=film"))
        titles = self.items("t=search&apikey=secret")
        self.assertEqual(len(titles), 7, titles)
        self.assertIn("Noch.Ein.Film.2022.German.1080p-XY", titles)
        # Fix A: "ray" als Substring von "bluray" darf nicht matchen
        self.assertIn("Bluray.Sammlung.German.1080p-GRP", self.items("t=search&apikey=secret&q=bluray"))
        # Fix B: geschätzte Groesse reicht fuer den Filter
        self.assertIn("Ohne.Groesse.2021.German.1080p-NO", titles)
        self.assertGreater(int(self.attr("t=search&apikey=secret&q=ohne groesse", "size")), 0)
        self.assertNotIn("Kaputt.Film.2020.German.1080p-XX", titles)
        self.assertNotIn("English.Movie.2023.1080p", titles)
        self.assertEqual(self.items("t=search&apikey=secret&q=der film 2023"), ["Der.Film.2023.German.DL.1080p-GRP"])
        self.assertEqual(self.items("t=search&apikey=secret&q=derfilm"), ["Der.Film.2023.German.DL.1080p-GRP"])
        # kurzes Token "ray": nur Wortanfang, nicht Substring in "bluray"
        self.assertEqual(self.items("t=search&apikey=secret&q=blu"), ["Bluray.Sammlung.German.1080p-GRP"])
        self.assertEqual(self.items("t=search&apikey=secret&q=ray"), [])
        self.assertEqual(self.items("t=tvsearch&apikey=secret&q=die serie&season=1&ep=2"), ["Die.Serie.S01E02.German.720p.WEB-ABC"])
        self.assertEqual(len(self.items("t=tvsearch&apikey=secret&season=1")), 2)
        self.assertEqual(self.items("t=search&apikey=secret&cat=5000&q=film"), [])

        root = ET.fromstring(self.get("t=search&apikey=secret&q=der film"))
        link = root.find("channel/item/link").text
        with urllib.request.urlopen(link) as r:
            nzb = ET.fromstring(r.read())
        ns = {"n": "http://www.newzbin.com/DTD/2003/nzb"}
        files = nzb.findall("n:file", ns)
        self.assertEqual(len(files), 2)
        segs = [s.text for s in nzb.iter("{http://www.newzbin.com/DTD/2003/nzb}segment")]
        self.assertEqual(sorted(segs), ["a1@x", "a2@x", "a3@x"])
        self.assertIn('code="300"', self.get("t=get&apikey=secret&id=9999"))

        # --- Backfill: komplettes Release (2 Dateien à 2 Segmente) VOR dem Scanfenster ---
        for i, (fc, seg, mid) in enumerate([("[01/02]", 1, "<o1@x>"), ("[01/02]", 2, "<o2@x>"),
                                            ("[02/02]", 1, "<o3@x>"), ("[02/02]", 2, "<o4@x>")]):
            ARTICLES["alt.binaries.test"].insert(i,
                (i, f'Old.Film.1999.German.DVDRip-ALT {fc} - "old.part{fc[2]}.rar" yEnc ({seg}/2)',
                 "z@x", OLD, mid, 123456))
        state_before = self.scan_state()
        import sqlite3 as _sq
        _c = _sq.connect(os.environ["DB_PATH"])
        self.assertIsNone(_c.execute("SELECT 1 FROM bf_state WHERE id=1").fetchone(), "kein Lauf aktiv")
        _c.close()
        self.backfill.run(days=13, groups=["alt.binaries.test"], workers=2)
        _c = _sq.connect(os.environ["DB_PATH"])
        _bf = _c.execute("SELECT total, done FROM bf_state WHERE id=1").fetchone()
        self.assertIsNone(_bf, "bf_state wird am Ende aufgeräumt")  # Ende -> delete
        _c.close()
        # Restart-Sicherheit: alles nochmal laufen lassen, darf nichts ändern
        self.backfill.run(days=13, groups=["alt.binaries.test"], workers=2)
        self.assertEqual(self.scan_state(), state_before, "state darf durch Backfill nicht wachsen")
        titles = self.items("t=search&apikey=secret&q=old film")
        self.assertEqual(titles, ["Old.Film.1999.German.DVDRip-ALT"], titles)
        self.assertGreaterEqual(int(self.attr("t=search&apikey=secret&q=old film", "size")), 100_000)

        from indexer import config
        import importlib

        # --- Deobfuskation: PAR2-Body liefert echten Namen
        titles = self.items("t=search&apikey=secret&q=top secret")
        self.assertEqual(titles, [], "vor Deobfuskation unsichtbar")
        self.deobfuskate.run()
        self.assertEqual(self.items("t=search&apikey=secret&q=top secret"),
                         ["Top.Secret.2024.GERMAN.1080p.WEB.h264-GRP"])

        # --- Prune mit Zweitserver: "gone@x" ist auf Server 2 (LenientNNTP) noch da -> bleibt
        self.prune.run()
        titles = self.items("t=search&apikey=secret")
        self.assertIn("Alt.Film.2001.German.XviD", titles, "Zweitserver hält das Release")
        # --- Ohne Zweitserver (nur primär): 430 -> Release wird gelöscht
        os.environ["NNTP2_HOST"] = ""
        importlib.reload(config)
        importlib.reload(self.prune)
        self.prune.run()
        titles = self.items("t=search&apikey=secret")
        self.assertNotIn("Alt.Film.2001.German.XviD", titles)
        self.assertIn("Der.Film.2023.German.DL.1080p-GRP", titles)
        self.assertIn("Top.Secret.2024.GERMAN.1080p.WEB.h264-GRP", titles, "deobfuskiertes Release sichtbar")
        self.assertEqual(len(titles), 8)


if __name__ == "__main__":
    unittest.main()

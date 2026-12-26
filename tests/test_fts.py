"""FTS5-Suchindex: Migration bestehender DBs, Trigger-Synchronität, gleiche Treffer wie LIKE.

python3 -m unittest tests.test_fts -v
"""
import os
import sqlite3
import tempfile
import time
import unittest

from indexer import api, db, normalize

TITLES = [
    "Der.Film.2023.German.DL.1080p-GRP",
    "Bluray.Sammlung.German.1080p-GRP",
    "Die.Serie.S01E02.German.720p.WEB-ABC",
    "Die.Serie.S01E03.German.720p.WEB-ABC",
    "Ray.Donovan.S02E01.German.DL.1080p",
    "Tatort.Muenster.Das.Ende.German.2160p.UHD",
    "Top.Secret.1984.German.AC3.DVDRip",
    "Filme.Der.Woche.German.XviD",
    "Ein.Ab.Und.Zu.German.WEB",
    "A.Team.German.DL.720p",
]
QUERIES = [
    "film", "der film 2023", "derfilm", "blu", "ray", "die serie", "serie s01e02", "german",
    "1080p", "uhd", "top secret", "ab", "a", "zu", "e0", "muenster ende", "nichtvorhanden",
    "WEB abc", "germ", "s01", "dl 720p", "team", "Münster",
]


def _insert(conn, i, title):
    conn.execute(
        "INSERT INTO releases(rkey,title,title_compact,title_words,grp,category,posted,added,size,complete)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (f"{normalize.compact(title)}|p{i}", title, normalize.compact(title), normalize.title_words(title),
         "alt.binaries.test", 2000, 1_700_000_000 + i, int(time.time()), 10**9, 1.0),
    )


def _like_ids(conn, q):
    text = api._text_filter(q)
    if not text:
        return sorted(r[0] for r in conn.execute("SELECT id FROM releases"))
    conds = " AND ".join("(" + " OR ".join(f"{c} LIKE ?" for _ in ps) + ")" for c, ps in text)
    return sorted(r[0] for r in conn.execute(f"SELECT id FROM releases WHERE {conds}", [p for _, ps in text for p in ps]))


def _fts_ids(conn, q):
    text = api._text_filter(q)
    if not text:
        return sorted(r[0] for r in conn.execute("SELECT id FROM releases"))
    conds = " AND ".join("(" + " OR ".join(f"{c} LIKE ?" for _ in ps) + ")" for c, ps in text)
    return sorted(r[0] for r in conn.execute(
        f"SELECT id FROM releases WHERE id IN (SELECT rowid FROM releases_fts WHERE {conds})",
        [p for _, ps in text for p in ps]))


def _integrity(conn):
    conn.execute("INSERT INTO releases_fts(releases_fts, rank) VALUES('integrity-check', 1)")


class FTS(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "t.db")

    def _old_db(self):
        """DB im Zustand vor dem FTS-Update: Schema ohne releases_fts, mit Daten."""
        conn = db.connect(self.path)
        conn.execute("DROP TABLE releases_fts")
        for t in ("ai", "ad", "au"):
            conn.execute(f"DROP TRIGGER releases_fts_{t}")
        conn.commit()
        self.assertFalse(db.has_fts(conn))
        for i, t in enumerate(TITLES):
            _insert(conn, i, t)
        conn.commit()
        conn.close()

    def test_migration_fills_index(self):
        self._old_db()
        conn = db.connect(self.path)
        self.assertTrue(db.has_fts(conn))
        _integrity(conn)
        n = conn.execute("SELECT COUNT(*) FROM releases_fts WHERE title_compact LIKE '%german%'").fetchone()[0]
        self.assertEqual(n, len(TITLES))
        # zweites connect: nichts doppelt
        db.connect(self.path).close()
        _integrity(conn)

    def test_same_hits_as_like(self):
        self._old_db()
        conn = db.connect(self.path)
        for q in QUERIES:
            self.assertEqual(_fts_ids(conn, q), _like_ids(conn, q), q)

    def test_triggers_insert_rename_delete(self):
        conn = db.connect(self.path)
        for i, t in enumerate(TITLES):
            _insert(conn, i, t)
        # Pseudo ohne Titel (wie obfuskierte Posts), danach per Deobfuskation benannt
        conn.execute(
            "INSERT INTO releases(rkey,title,title_compact,title_words,grp,category,posted,added)"
            " VALUES('x|p','','','','g',2000,1,1)")
        rid = conn.execute("SELECT id FROM releases WHERE rkey='x|p'").fetchone()[0]
        new = "Geheim.Benannt.German.1080p"
        conn.execute("UPDATE releases SET title=?, title_compact=?, title_words=? WHERE id=?",
                     (new, normalize.compact(new), normalize.title_words(new), rid))
        # Scan-Updates ändern keine Titelspalten (Trigger feuert nicht, Index bleibt gültig)
        conn.execute("UPDATE releases SET size=5, complete=0.5 WHERE id=?", (rid,))
        conn.execute("DELETE FROM releases WHERE title LIKE 'Top.Secret%'")
        conn.commit()
        _integrity(conn)
        self.assertEqual(_fts_ids(conn, "geheim benannt"), [rid])
        self.assertEqual(_fts_ids(conn, "top secret"), [])
        for q in QUERIES:
            self.assertEqual(_fts_ids(conn, q), _like_ids(conn, q), q)

    def test_api_search_fts_and_fallback_agree(self):
        conn = db.connect(self.path)
        for i, t in enumerate(TITLES):
            _insert(conn, i, t)
        conn.commit()
        api._local.db = conn
        try:
            orig = db.has_fts
            for q in QUERIES:
                with_fts = [r["id"] for r in api.search({"q": q})[0]]
                db.has_fts = lambda c: False
                try:
                    without = [r["id"] for r in api.search({"q": q})[0]]
                finally:
                    db.has_fts = orig
                self.assertEqual(with_fts, without, q)
        finally:
            del api._local.db

    def test_parallel_connect_is_safe(self):
        """Mehrere Prozesse (api/status/scheduler/backfill) verbinden gleichzeitig."""
        self._old_db()
        conns = [sqlite3.connect(self.path, timeout=30) for _ in range(3)]
        conns[0].execute("BEGIN IMMEDIATE")  # anderer Schreiber hält kurz die Sperre
        conns[0].commit()
        a = db.connect(self.path)
        b = db.connect(self.path)
        _integrity(a)
        self.assertTrue(db.has_fts(b))
        for c in conns:
            c.close()


if __name__ == "__main__":
    unittest.main()

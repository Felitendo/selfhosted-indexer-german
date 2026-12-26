"""SQLite-Schema und Verbindung."""
import logging
import os
import sqlite3

from . import config

log = logging.getLogger("db")

# Volltext-Index für die Suche (FTS5, Trigram-Tokenizer). Trigram beantwortet
# LIKE '%…%' über den Index statt per Full-Scan – gleiche Treffer wie vorher.
# External Content: die Texte liegen weiter nur in `releases`, die Trigger halten
# den Index synchron (auch für Prozesse mit älterem Code, die Trigger leben in der DB).
FTS_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS releases_fts USING fts5("
    "title_compact, title_words, content='releases', content_rowid='id', tokenize='trigram')",
    "CREATE TRIGGER IF NOT EXISTS releases_fts_ai AFTER INSERT ON releases BEGIN "
    "INSERT INTO releases_fts(rowid, title_compact, title_words) "
    "VALUES (new.id, new.title_compact, new.title_words); END",
    "CREATE TRIGGER IF NOT EXISTS releases_fts_ad AFTER DELETE ON releases BEGIN "
    "INSERT INTO releases_fts(releases_fts, rowid, title_compact, title_words) "
    "VALUES ('delete', old.id, old.title_compact, old.title_words); END",
    "CREATE TRIGGER IF NOT EXISTS releases_fts_au AFTER UPDATE OF title_compact, title_words ON releases BEGIN "
    "INSERT INTO releases_fts(releases_fts, rowid, title_compact, title_words) "
    "VALUES ('delete', old.id, old.title_compact, old.title_words); "
    "INSERT INTO releases_fts(rowid, title_compact, title_words) "
    "VALUES (new.id, new.title_compact, new.title_words); END",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS releases (
    id            INTEGER PRIMARY KEY,
    rkey          TEXT NOT NULL UNIQUE,      -- title_compact|poster
    title         TEXT NOT NULL,
    title_compact TEXT NOT NULL,
    grp           TEXT NOT NULL,             -- Gruppe, in der das Release zuerst gesehen wurde
    category      INTEGER NOT NULL,
    season        INTEGER,
    episode       INTEGER,
    poster        TEXT,
    size          INTEGER NOT NULL DEFAULT 0,
    files         INTEGER NOT NULL DEFAULT 0,
    parts         INTEGER NOT NULL DEFAULT 0,
    first_msgid   TEXT,
    posted        INTEGER,                   -- Unix-Zeit, ältester Artikel
    added         INTEGER NOT NULL,
    checked       INTEGER                    -- letzter erfolgreicher Prune-Check
);
CREATE INDEX IF NOT EXISTS releases_posted ON releases(posted DESC);
CREATE INDEX IF NOT EXISTS releases_se ON releases(season, episode);

CREATE TABLE IF NOT EXISTS articles (
    id          INTEGER PRIMARY KEY,
    release_id  INTEGER NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    message_id  TEXT NOT NULL UNIQUE,        -- ohne <>
    grp         TEXT NOT NULL,
    file_key    TEXT NOT NULL,               -- Subject ohne Segment-Marker
    part        INTEGER NOT NULL,
    total       INTEGER NOT NULL,
    bytes       INTEGER NOT NULL,
    posted      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS articles_release ON articles(release_id);

CREATE TABLE IF NOT EXISTS state (
    grp          TEXT PRIMARY KEY,
    last_article INTEGER NOT NULL,
    updated      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS bf_done (
    k TEXT PRIMARY KEY  -- Backfill-Fortschritt: "<Gruppe>:<Blockstart>"
);

-- Tiefen-Backfill je Server (Artikelnummern sind pro Provider verschieden)
CREATE TABLE IF NOT EXISTS deep_floor (
    srv   TEXT NOT NULL,                   -- host:port
    grp   TEXT NOT NULL,
    floor INTEGER NOT NULL,                -- tiefste geplante Artikelnummer auf diesem Server
    PRIMARY KEY (srv, grp)
);
CREATE TABLE IF NOT EXISTS deep_plan (
    id      INTEGER PRIMARY KEY,
    srv     TEXT NOT NULL,
    grp     TEXT NOT NULL,
    lo      INTEGER NOT NULL,
    hi      INTEGER NOT NULL,
    created INTEGER NOT NULL,
    done    INTEGER NOT NULL DEFAULT 0     -- 0 = nächste Nacht nachholen
);

-- Backfill-Fortschritt je Server (Dashboard)
CREATE TABLE IF NOT EXISTS bf_progress (
    srv          TEXT PRIMARY KEY,         -- host:port
    name         TEXT NOT NULL,            -- primär/sekundär
    total        INTEGER NOT NULL DEFAULT 0,
    done         INTEGER NOT NULL DEFAULT 0,
    articles_new INTEGER NOT NULL DEFAULT 0,
    hits         INTEGER NOT NULL DEFAULT 0,
    started      INTEGER NOT NULL,
    updated      INTEGER NOT NULL
);

-- Läufe (Nightly, Backfill) fürs Dashboard
CREATE TABLE IF NOT EXISTS runs (
    id       INTEGER PRIMARY KEY,
    job      TEXT NOT NULL,
    started  INTEGER NOT NULL,
    finished INTEGER,
    ok       INTEGER,                      -- NULL = läuft, 1 = ok, 0 = Fehler
    info     TEXT
);

-- TMDB-Antworten (ID -> Titel), damit nicht jede Suche TMDB fragt
CREATE TABLE IF NOT EXISTS tmdb_cache (
    k       TEXT PRIMARY KEY,              -- z. B. "imdb:tt0111161"
    v       TEXT NOT NULL,                 -- JSON: {"titles": [...], "year": 1994}
    fetched INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS bf_state (
    id INTEGER PRIMARY KEY CHECK (id=1),   -- laufender Backfill (für die Statusseite)
    total INTEGER NOT NULL DEFAULT 0,      -- geplante Artikel
    done INTEGER NOT NULL DEFAULT 0,       -- verarbeitete Artikel
    releases_found INTEGER NOT NULL DEFAULT 0,
    articles_new INTEGER NOT NULL DEFAULT 0,
    started INTEGER NOT NULL,
    updated INTEGER NOT NULL
);
"""


def connect(path=None, autocommit=False):
    """autocommit=True: Transaktionen explizit steuern (BEGIN IMMEDIATE) – für parallele Schreiber."""
    path = path or config.DB_PATH
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(path, timeout=60, check_same_thread=False,
                           isolation_level=None if autocommit else "")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=60000")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(releases)")}
    for name, ddl in (
        ("files_expected", "INTEGER NOT NULL DEFAULT 0"),  # aus [14/23]
        ("parts_expected", "INTEGER NOT NULL DEFAULT 0"),  # Summe der (x/N) je Datei
        ("complete", "REAL NOT NULL DEFAULT 0"),           # 0..1
        ("title_words", "TEXT NOT NULL DEFAULT ''"),       # |der|film|2023|... für Wortgrenzen-Suche
    ):
        if name not in cols:
            try:
                conn.execute(f"ALTER TABLE releases ADD COLUMN {name} {ddl}")
            except sqlite3.OperationalError:  # parallel von anderem Prozess angelegt
                pass
    conn.commit()
    _backfill_title_words(conn)
    _ensure_fts(conn)


# Was die API ausliefert – EINE Definition für API und Dashboard (Bruchstücke und
# unbenannte Pseudos ausblenden; size=0 = Größe unbekannt, zählt als ok)
VISIBLE_SQL = "complete >= ? AND (size >= ? OR size = 0) AND title != ''"


def visible_args():
    return [config.MIN_COMPLETE, config.MIN_SIZE_MB * 1_000_000]


def run_start(job):
    """Lauf protokollieren (Dashboard). -> id"""
    import time
    c = connect()
    try:
        cur = c.execute("INSERT INTO runs(job, started) VALUES(?, ?)", (job, int(time.time())))
        c.execute("DELETE FROM runs WHERE id <= ? - 200", (cur.lastrowid,))  # nur die letzten 200
        c.commit()
        return cur.lastrowid
    finally:
        c.close()


def run_end(run_id, ok, info=""):
    import time
    c = connect()
    try:
        c.execute("UPDATE runs SET finished=?, ok=?, info=? WHERE id=?",
                  (int(time.time()), 1 if ok else 0, str(info)[:500], run_id))
        c.commit()
    finally:
        c.close()


def has_fts(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='releases_fts'"
    ).fetchone() is not None


def _ensure_fts(conn):
    """FTS-Index + Trigger einmalig anlegen und aus `releases` füllen – idempotent.

    BEGIN IMMEDIATE sperrt andere Schreiber (Scan/Backfill in anderen Containern),
    damit zwischen Anlegen der Trigger und `rebuild` kein Release verloren geht.
    Ohne FTS5/Trigram (SQLite < 3.34) bleibt alles beim alten LIKE-Weg.
    """
    if has_fts(conn):
        return
    conn.commit()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not has_fts(conn):  # könnte ein anderer Prozess inzwischen angelegt haben
            for ddl in FTS_DDL:
                conn.execute(ddl)
            conn.execute("INSERT INTO releases_fts(releases_fts) VALUES ('rebuild')")
            log.info("Suchindex releases_fts angelegt und gefüllt")
        conn.commit()
    except sqlite3.OperationalError as e:
        conn.rollback()
        log.warning("FTS5-Suchindex nicht verfügbar (%s) – Suche bleibt bei LIKE", e)


def _backfill_title_words(conn):
    """Alte Reihen (vor der Spalte) einmalig mit title_words füllen – idempotent."""
    if not conn.execute("SELECT 1 FROM releases WHERE title_words='' LIMIT 1").fetchone():
        return
    from . import normalize

    rows = conn.execute("SELECT id, title FROM releases WHERE title_words=''").fetchall()
    for r in rows:
        conn.execute("UPDATE releases SET title_words=? WHERE id=?", (normalize.title_words(r[1]), r[0]))
    conn.commit()

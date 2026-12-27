# Deutsch-Indexer

Selbst gehosteter Newznab-Indexer für deutschsprachige Usenet-Releases. Nur Python-Standardbibliothek (`ssl`, `socket`, `sqlite3`, `http.server`, `zlib`), SQLite mit WAL, Betrieb als Docker-Stack.

```
NNTP-Provider A/B ──XOVER/HEAD/STAT/BODY──▶ scan · backfill · deobfuskate · prune · avail
                                               │
                                               ▼
                                            SQLite (FTS5)
                                               │
          api (Newznab)  ◀────────────────────┤──────▶ status (Dashboard + Backfill-Steuerung)
          proxy (eigene DB + Bezahl-Indexer) ◀─┘
                 ▲
     Sonarr / Radarr / Prowlarr / AIOStreams
```

## Funktionen

- **Scan und Backfill über mehrere Provider:** Artikelnummern sind je Provider verschieden, deshalb hat jeder Server eigenen Fortschritt. Der Backfill teilt Gruppen zeitlich zwischen den Servern auf (`--split`, `--share`), Übergänge laufen über das Posting-Datum. Jede Gruppe wird von neu nach alt gelesen, aktuelle Releases sind also zuerst da. Abbrüche werden wiederholt, gescheiterte Abschnitte bekommen einen zweiten Durchgang.
- **Deutsch-Filter** mit Wortgrenzen, Kategorien Filme 2000 und TV 5000 (SD/HD/UHD), Folgen `S01E02`, Mehrfachfolgen und Folgen ohne Staffel (`E03`).
- **Suche** über FTS5 mit Trigram (Teilwort-Suche), ID-Suche (`imdbid`/`tvdbid`/`tmdbid`) und Übersetzung von Freitext über TMDB: Ein englischer Titel findet auch das deutsche Release.
- **Qualität:** Bruchstücke werden ausgeblendet (Vollständigkeit, Mindestgröße). Prune entfernt Releases, die bei allen Providern weg sind, und eine Verfügbarkeitsprüfung per `STAT`-Stichproben blendet Releases aus, die durch Takedowns kaputt sind.
- **Aggregator-Proxy:** fasst mehrere Newznab-Indexer und die eigene DB zusammen, mit Sprach-Rangfolge, Duplikaten nur einmal (eigene vollständige Releases bevorzugt) und Cap je Titel und Auflösung. Upstream-Keys bleiben intern.
- **Dashboard:** Fortschritt je Server, Gruppen, Läufe und ein Formular „Backfill erweitern“ (mit API-Key, ohne Docker-Zugriff).

## Dienste (`portainer-stack.yml`)

| Dienst | Befehl | Zweck |
|---|---|---|
| `api` | `python -m indexer.api` | Newznab-API (`t=caps`, `search`, `tvsearch`, `movie`, `get`) |
| `proxy` | `python -m indexer.proxy` | Aggregator über eigene DB + `PROXY_UPSTREAMS` |
| `status` | `python -m indexer.status` | Dashboard, Backfill-Aufträge |
| `scheduler` | `python -m indexer.scheduler` | Nacht-Lauf (`NIGHTLY_AT`), Zwischen-Scan (`SCAN_INTERVAL_MIN`) und Dashboard-Aufträge |

Der Nacht-Lauf macht Scan → Deobfuskation → Tiefen-Portion → Prune → Verfügbarkeit. Läuft gerade ein Backfill, scannt er trotzdem die neuen Releases und holt den Rest nach, sobald der Backfill fertig ist.

Mit `SCAN_INTERVAL_MIN=60` holt ein Zwischen-Scan zusätzlich jede Stunde die neuen Artikel, auch während eines Backfills. Er nutzt höchstens `SCAN_INTERVAL_CONNECTIONS` Verbindungen, damit für Streams genug übrig bleibt. Ist nach Ablauf der Zeit eine Gruppe noch nicht fertig, folgt ihr Rest beim nächsten Scan.

Vor jedem Nacht-Lauf und jedem Backfill wird die Struktur der Datenbank geprüft. Ist sie beschädigt, wird nichts mehr geschrieben und der Fehler steht im Dashboard unter den Läufen oder beim Auftrag.

## Installation

1. Image bauen: `docker build -t deutsch-indexer:latest .`
2. Stack starten, zum Beispiel in Portainer mit dem Inhalt von `portainer-stack.yml` oder per `docker compose -f portainer-stack.yml up -d`. Die Umgebungsvariablen sind unten aufgeführt.
3. Gruppen prüfen: `docker exec <scheduler> python -m indexer.groups`
4. Ersten Backfill im Dashboard über „Backfill erweitern“ starten, oder per Befehl: `python -m indexer.backfill --days 28 --split --share 1.0 --group …`

Wichtig bei Portainer: Variablen kommen nur in den Container, wenn die Stack-Datei sie in `x-env` bzw. beim Dienst ausdrücklich durchreicht.

## Konfiguration (Auszug)

```
NNTP_HOST / NNTP_PORT / NNTP_USER / NNTP_PASS / NNTP_SSL      Primärserver
NNTP2_HOST / … / NNTP2_CONNECTIONS                            Zweitserver (optional)
SCAN_CONNECTIONS(6)  XOVER_BLOCK(10000)  BACKFILL_PER_NIGHT    Scan/Backfill
GROUPS (kommagetrennt, a.b. = alt.binaries.)                   sonst groups.txt
API_KEY / API_PORT / STATUS_PORT / PROXY_PORT / PUBLIC_URL     Dienste
MIN_COMPLETE_PCT(90)  MIN_SIZE_MB(50)                          Sichtbarkeit
TMDB_API_KEY  TMDB_ALT_COUNTRIES(DE,AT,CH,US,GB)               ID-Suche und Übersetzung
PROXY_UPSTREAMS = name|https://basis-url|key;…                 nur im proxy-Dienst
AVAIL_SAMPLES(5)  AVAIL_HIDE_MISSING(2)  AVAIL_RECHECK_DAYS(3)  Verfügbarkeitsprüfung
NIGHTLY_AT(03:00)  TZ(Europe/Berlin)
SCAN_INTERVAL_MIN(0 = aus)  SCAN_INTERVAL_CONNECTIONS(10)      Zwischen-Scan
```

## In Sonarr / Radarr / Prowlarr / AIOStreams

Newznab, URL `http://SERVER:PORT`, API-Pfad `/api`, API-Key wie `API_KEY`. Kategorien: Filme `2000,2030,2040,2045`, TV `5000,5030,5040,5045`. Für den Aggregator den Proxy-Port verwenden.

## Tests

```bash
python3 -m unittest tests.test_e2e tests.test_normalize tests.test_deobfuskate tests.test_fts \
  tests.test_multiserver tests.test_proxy tests.test_jobs tests.test_features
```

Alles läuft offline mit Fake-NNTP-Servern (verschiedene Artikelnummern je Provider, kürzere Retention, Verbindungsabbrüche), Fake-Upstreams und Fake-TMDB.

# Deutsch-Indexer

Selfhosted Newznab-Indexer für deutschsprachige Usenet-Releases. Nur Python-stdlib (`ssl`, `socket`, `sqlite3`, `http.server`).

```
NNTP ──GROUP/XOVER──▶ scan.py ──▶ SQLite ◀── api.py (Newznab) ◀── Sonarr/Radarr/AIOStreams
                       prune.py ──HEAD──▶ 430 = Retention abgelaufen → löschen
```

## Aufbau

| Datei | Zweck |
|---|---|
| `indexer/nntp.py` | NNTP-Client: TLS, AUTHINFO (281), GROUP, XOVER/OVER, HEAD/STAT |
| `indexer/normalize.py` | Subject → Titel (Part-Marker, yEnc, Quotes, Thunder-News-Prefixe, Größen), Deutsch-Regex, Junk-Filter, Kategorie, SxxEyy |
| `indexer/scan.py` | Inkrementeller Scan, Blöcke à `XOVER_BLOCK`, State pro Gruppe, Commit pro Block |
| `indexer/prune.py` | HEAD auf `first_msgid` aller Releases > 24 h, 430 → Release + Artikel löschen |
| `indexer/nightly.py` | Scan + Prune, mit Lock gegen Doppelläufe |
| `indexer/api.py` | Newznab: `t=caps`, `search`, `movie`, `tvsearch`, `get`/`getnzb` |
| `indexer/scheduler.py` | Optionaler Scheduler-Container statt systemd |
| `deploy/systemd/` | `deutsch-indexer-api.service`, `nightly.service`, `deutsch-indexer-scan.timer` |

## Installation über Portainer

1. Image auf dem Host bauen: Portainer → Images → Build a new image → Upload (Tarball aus `Dockerfile`, `indexer/`, `groups.txt`), Name `deutsch-indexer:latest`.
2. Stacks → Add stack → Inhalt von `portainer-stack.yml`, Environment variables: `NNTP_HOST`, `NNTP_USER`, `NNTP_PASS`, `API_PORT`, `API_KEY`, `GROUPS` (kommagetrennt), optional `RUN_ON_START=1` für sofortigen Scan.
3. Der `scheduler`-Container startet den Nightly täglich um 03:00 Europe/Berlin. Daten liegen im Volume `deutsch-indexer_indexer-data`.
4. Gruppen prüfen: Container `deutsch-indexer-scheduler-1` → Console (`/bin/sh`) → `python -m indexer.groups`.
5. Nach Code-Änderungen: Image neu bauen und den Stack mit „Update the stack“ neu starten. Watchtower ist per Label ausgeschlossen.

## Installation (Server mit Docker + systemd)

```bash
sudo mkdir -p /opt/deutsch-indexer && sudo chown $USER /opt/deutsch-indexer
# Projekt nach /opt/deutsch-indexer kopieren, dann:
cd /opt/deutsch-indexer
cp .env.example .env        # NNTP_HOST/PORT/USER/PASS, API_PORT, API_KEY eintragen
nano groups.txt             # gewünschte Newsgroups
mkdir -p data && chown 1000:1000 data   # bzw. PUID/PGID aus .env
docker compose build

# Erstscan (kann je nach BACKFILL_ARTICLES lange dauern):
docker compose run --rm nightly

# systemd
sudo cp deploy/systemd/* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now deutsch-indexer-api.service
sudo systemctl enable --now deutsch-indexer-scan.timer
systemctl list-timers deutsch-indexer-scan.timer
journalctl -u nightly -f
```

Ohne systemd geht's auch rein mit Docker: `docker compose up -d api` und
`docker compose --profile scheduler up -d scheduler` (täglich `NIGHTLY_AT` in `TZ`).
Nimm **entweder** den Timer **oder** den Scheduler, nicht beides. Der Lock in `nightly.py` verhindert aber ohnehin parallele Läufe.

Einzelne Schritte manuell:
```bash
docker compose run --rm nightly python -m indexer.scan --group alt.binaries.tv.german
docker compose run --rm nightly python -m indexer.scan --group alt.binaries.movies --backfill 2000000
docker compose run --rm nightly python -m indexer.prune
```

## API

```
http://SERVER:API_PORT/api?t=caps
http://SERVER:API_PORT/api?t=search&q=titel+2023&apikey=KEY
http://SERVER:API_PORT/api?t=tvsearch&q=serie&season=1&ep=2&apikey=KEY
http://SERVER:API_PORT/api?t=get&id=123&apikey=KEY      (auch t=getnzb)
```
Weitere Parameter: `cat` (z. B. `2000,5040`), `limit` (max. 100), `offset`, `maxage` (Tage). Leere Query liefert die neuesten 100.
Suche: Query-Tokens werden kompaktiert (Kleinbuchstaben, Umlaute → ae/oe/ue, nur a-z0-9), und jedes Token muss im kompaktierten Titel vorkommen.

## In Sonarr / Radarr / Prowlarr / AIOStreams

Settings → Indexers → **Newznab** → Custom:
- URL: `http://SERVER:API_PORT` (Sonarr/Radarr in Docker auf demselben Host: Container-Netz bzw. `http://host.docker.internal:API_PORT` / Host-IP)
- API Path: `/api`
- API Key: Wert aus `.env` (bei leerem `API_KEY` irgendetwas eintragen)
- Kategorien: Radarr `2000,2030,2040,2045`, Sonarr `5000,5030,5040,5045`

## Hinweise

- **Erstscan:** `BACKFILL_ARTICLES` begrenzt, wie weit pro Gruppe zurückgegangen wird. `alt.binaries.movies` u. ä. haben Milliarden Artikel, ein Komplett-Backfill dauert Tage und belegt viel DB-Platz. Danach läuft der Scan nur noch ab `state.last_article`.
- **Abbruchsicher:** Der State wird nach jedem XOVER-Block committed. Ein abgebrochener Lauf setzt beim nächsten Start genau dort fort.
- **Prune:** Prüft jede Nacht jedes Release älter als 24 h sequenziell (≈ 10–30 ms pro HEAD). Bei sehr vielen Releases ist `PRUNE_COMMAND=STAT` billiger und hat dieselbe 430-Semantik.
- **Deutsch-Filter** greift auf Titel und Dateinamen (nicht auf Sponsor-Prefixe), mit Wortgrenzen, die `.`, `-`, `_` und Leerzeichen als Trenner behandeln: `German_DL` ✓, `Germanicus` ✗.
- Releases werden über `kompakter Titel + Poster` zusammengefasst. Vollständig obfuskierte Posts (Hash-Subjects) ohne deutschen Marker fallen raus.

## Tests

```bash
python3 -m unittest tests.test_e2e -v   # Fake-NNTP-Server, Scan → API → NZB → Prune
```

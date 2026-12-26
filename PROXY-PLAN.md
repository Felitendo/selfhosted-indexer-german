# FEATURE-IDEE — Aggregator-Proxy („deutsch-index" neben dem eigenen Indexer)

Status: **umgesetzt am 26.12.2026** (`indexer/proxy.py`, Tests `tests/test_proxy.py`, Dienst `proxy` auf Port 9119). Entscheidung `t=get`: Durchgriff (Keys bleiben intern). Live seit 26.12.2026 (Upstreams: zwei Bezahl-Indexer + eigene DB); Upstream-Attribute per Whitelist, keine Upstream-URLs/Keys im Feed.

Ursprünglicher Plan: Wann umsetzen: wenn die Indexer-Integration
(Sonarr/Radarr/AIOStreams) steht und der Backfill durchgelaufen ist.

## Was er soll

Ein zustandsloser HTTP-Proxy auf eigenem Port (9119), der im selben Portainer-Stack
läuft und mehrere Newznab-Quellen (Bezahl-Indexer mit eigenem API-Key) bündelt:

```
AIOStreams/Sonarr ──t=tvsearch──▶ Proxy (:9119)
                                    │
                                    ├──▶ Bezahl-Indexer A (Key im Proxy-Env)
                                    ├──▶ Bezahl-Indexer B (Key im Proxy-Env)
                                    ├──▶ Bezahl-Indexer C (Key im Proxy-Env)
                                    └──▶ eigener Indexer (:9117)  ← unsere SQLite
                                    │
                        zusammenführen → Deutsch-Filter → Dedup →
                        Priorität (GERMAN/DL > MULTI > UNKNOWN) →
                        Cap: max. 2 Treffer pro Titel+Auflösung
                                    │
AIOStreams/Sonarr ◀──────eine Newznab-RSS-Antwort──────┘
```

## Nutzen

- **Ein Indexer-Eintrag** in den Apps statt vier; neue Quellen nur im Proxy dazuschalten.
- **Deutsche Vorfilterung**: Sonarr/Stremio bekommen nur deutschsprachige Kandidaten,
  nicht 60 englische Treffer. Weniger Fehlgriffe beim Download.
- **Dedup + Cap** (Regel „max. 2 vollständige Releases pro Titel +
  Auflösung"): saubere Listings, keine 4× denselben Film.
- **Keys zentral**: Upstream-API-Keys liegen nur im Proxy-Env, nicht in jeder App.
- **Eigener Indexer gleichrangig**: die eigene DB wird als weitere Quelle eingebunden
  — eigener Scan und Bezahl-Indexer ergänzen sich, statt doppelt verwaltet zu werden.

## Was er ausdrücklich NICHT tut

Kein Scraping fremder Seiten, kein Umgehen von Sperren, keine „Datenbesorgung" —
er nutzt ausschließlich die eigenen, bezahlten API-Accounts regulär und filtert deren
Antworten nur vor. Der Suchdurchgriff bleibt exakt der, den die Accounts ohnehin haben.

## Technische Umrisse (bei Implementierung)

- Modul `indexer/proxy.py`, nur stdlib (`http.server`, `urllib.request`, `xml.etree`).
- Routen: `t=caps`, `t=search|tvsearch|movie` (Weiterleitung an alle Upstreams, parallel
  via `ThreadPoolExecutor`), `t=get/getnzb` (Redirect bzw. Proxy-Durchgriff auf das
  NZB des jeweiligen Upstreams), `/health`.
- Filter/Priorität/Dedup wiederverwenden: Deutsch-Regex aus `normalize.py` (`is_german`),
  `title_words`-Matching für Sprach-Priorität (GERMAN/DL → MULTI → UNKNOWN).
- Upstreams konfigurierbar per Env, z. B.:
  `PROXY_UPSTREAMS=t=<URL>|key=<KEY>,t=<URL2>|key=<KEY2>` — Keys wie bei NNTP nur im
  Stack-Env, nie im Repo. Eigene DB als Special-Case direkt aus `sqlite3` lesen.
- Ergebnis-Cap: `PROXY_MAX_PER_TITLE=2` (pro Titel+Auflösung), Staffel-Genauigkeit wie
  Newznab (`season`/`ep` exakt, sonst Kategorie-Filter).
- Stack-Service `proxy` in `portainer-stack.yml`, Port `${PROXY_PORT:-9119}:8080`,
  Watchtower-Label, `healthcheck: disable: true` (wie scheduler).
- Fehlerverhalten: ein Upstream timeoutet/401 → Proxy liefert die Ergebnisse der
  übrigen weiter (kein Totalausfall), Fehler im `X-Proxy-Skipped`-Log.

## Offene Punkte vor Umsetzung

1. Klären, welche Upstreams tatsächlich vorhanden sind (Namen + Base-URLs, Keys im Stack).
2. Decission `t=get`: transparenter Redirect (App lädt selbst vom Upstream — Key wäre in
   der URL sichtbar) vs. Proxy-Durchgriff (Key bleibt intern; Empfehlung: Durchgriff).
3. Rate-Limits der Upstreams beachten (kleiner Puffer, Fehler 429 → kurzfristig skippen).

"""TMDB: externe IDs (imdbid/tvdbid/tmdbid) -> Titel für die Suche. Nur stdlib, mit Cache.

Liefert den deutschen Titel (TMDB_LANGUAGE, Standard de-DE – so heißen deutsche Releases
meist) und den Originaltitel. Ohne TMDB_API_KEY oder bei Fehlern: None (die API liefert
dann bei reiner ID-Suche keine Treffer statt der neuesten 100).

Auth: v4-Lese-Token ("eyJ…") als Bearer-Header, sonst v3-Key als api_key-Parameter.
Der Key wird nie geloggt.
"""
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

log = logging.getLogger("tmdb")
BASE = os.environ.get("TMDB_BASE", "https://api.themoviedb.org/3")  # für Tests überschreibbar
NEG_TTL = 86400  # Fehlschläge/keine Treffer: 1 Tag merken


def _get(path, params):
    key = config.TMDB_API_KEY
    if not key:
        return None
    params = dict(params)
    headers = {"Accept": "application/json", "User-Agent": "deutsch-indexer/1.0"}
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"
    else:
        params["api_key"] = key
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=6) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        log.warning("TMDB %s: HTTP %s", path, e.code)  # ohne URL (könnte den Key enthalten)
    except Exception as e:
        log.warning("TMDB %s: %s", path, type(e).__name__)
    return None


def _norm_imdb(v):
    v = str(v).strip()
    if not v:
        return None
    digits = re.sub(r"\D", "", v)
    return f"tt{int(digits):07d}" if digits else None


def _titles(obj, kind):
    if not obj:
        return None
    if kind == "movie":
        names = (obj.get("title"), obj.get("original_title"))
        date = obj.get("release_date") or ""
    else:
        names = (obj.get("name"), obj.get("original_name"))
        date = obj.get("first_air_date") or ""
    out = []
    for n in names:
        if n and n.strip() and n.strip().lower() not in (x.lower() for x in out):
            out.append(n.strip())
    year = int(date[:4]) if date[:4].isdigit() else None
    return {"titles": out, "year": year} if out else None


def _lookup(kind, imdbid=None, tvdbid=None, tmdbid=None):
    lang = {"language": config.TMDB_LANGUAGE}
    if tmdbid:
        return _titles(_get(f"/{'movie' if kind == 'movie' else 'tv'}/{int(tmdbid)}", lang), kind)
    if imdbid:
        res = _get(f"/find/{imdbid}", {**lang, "external_source": "imdb_id"})
    elif tvdbid:
        res = _get(f"/find/{int(tvdbid)}", {**lang, "external_source": "tvdb_id"})
    else:
        return None
    if not res:
        return None
    hits = res.get("movie_results" if kind == "movie" else "tv_results") or []
    return _titles(hits[0], kind) if hits else None


def resolve(conn, kind, params):
    """kind: 'movie' | 'tv'. params: Newznab-Parameter. -> {"titles": [...], "year": …} | None.
    None auch, wenn keine ID übergeben wurde."""
    ids = {}
    if params.get("tmdbid", "").strip().isdigit():
        ids["tmdbid"] = params["tmdbid"].strip()
    elif params.get("imdbid", "").strip():
        imdb = _norm_imdb(params["imdbid"])
        if imdb:
            ids["imdbid"] = imdb
    elif kind == "tv" and params.get("tvdbid", "").strip().isdigit():
        ids["tvdbid"] = params["tvdbid"].strip()
    if not ids:
        return None
    (src, val), = ids.items()
    k = f"{kind}:{src}:{val}"
    row = conn.execute("SELECT v, fetched FROM tmdb_cache WHERE k=?", (k,)).fetchone()
    now = int(time.time())
    if row:
        v = json.loads(row[0])
        ttl = config.TMDB_CACHE_DAYS * 86400 if v else NEG_TTL
        if now - row[1] < ttl:
            return v or None
    if not config.TMDB_API_KEY:
        return None
    v = _lookup(kind, **ids)
    try:
        conn.execute("INSERT INTO tmdb_cache(k, v, fetched) VALUES(?,?,?) "
                     "ON CONFLICT(k) DO UPDATE SET v=excluded.v, fetched=excluded.fetched",
                     (k, json.dumps(v or {}), now))
        conn.commit()
    except Exception as e:  # Cache ist nur Optimierung
        log.debug("tmdb_cache: %s", e)
    return v

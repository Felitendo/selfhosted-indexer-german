"""Status-Dashboard: Backfill-Fortschritt + Release-Zahlen, live (2s-Poll).

Liest dieselbe SQLite-DB wie api/scan (read-only) und rendert eine HTML-Seite.
Eigenständiger Container, Port 8080 -> Host PROXY-ungestört.

python -m indexer.status   (Container: deutsch-indexer-status-1)
"""
import html
import json
import logging
import os
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import backfill, config, db  # db/backfill nur für Konstanten/Zuordnung (Verbindung bleibt read-only)

log = logging.getLogger("status")

DB = config.DB_PATH

PAGE = """<!DOCTYPE html>
<html lang="de"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Deutsch-Indexer – Status</title>
<style>
:root{--bg:#0f1115;--card:#171a21;--txt:#e6e9ef;--mut:#8b93a3;--acc:#4f8cff;--ok:#3fbf7f;--warn:#f5a623}
*{box-sizing:border-box}
body{margin:0;font:15px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--txt);padding:24px}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--mut);margin:0 0 20px;font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-bottom:20px}
.card{background:var(--card);border:1px solid #232833;border-radius:12px;padding:14px 16px}
.card .k{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.06em}
.card .v{font-size:26px;font-weight:600;margin-top:4px}
.card .s{color:var(--mut);font-size:12px;margin-top:2px}
.bar{background:#232833;border-radius:8px;height:14px;overflow:hidden;margin:8px 0 4px}
.bar>div{height:100%;background:linear-gradient(90deg,var(--acc),var(--ok));transition:width .6s}
#bf{display:none}
table{width:100%;border-collapse:collapse;font-size:13px}
td,th{padding:6px 8px;text-align:left;border-bottom:1px solid #232833}
th{color:var(--mut);font-weight:500;font-size:12px;text-transform:uppercase;letter-spacing:.05em}
.grow{flex:1}.row{display:flex;gap:12px;align-items:center}
.mut{color:var(--mut)}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:12px;margin-bottom:20px}
.srv{display:grid;grid-template-columns:90px 1fr 260px;gap:10px;align-items:center;font-size:12px;color:var(--mut);margin-top:6px}
.srv .bar{margin:0;height:8px}
.ok{color:var(--ok)}.err{color:#ff6b6b}.run{color:var(--warn)}
</style></head><body>
<h1>Deutsch-Indexer</h1>
<p class="sub">Newznab-API: <span id="apiurl"></span> &middot; Seiten-Refresh: 2 s</p>

<div class="card" id="bf" style="margin-bottom:20px">
  <div class="row"><div class="grow">
    <div class="k">Backfill läuft</div>
    <div class="bar"><div id="bfbar" style="width:0%"></div></div>
    <div class="s"><span id="bfpct">0</span>% &middot; <span id="bfprog">–</span> von <span id="bftot">–</span> Artikeln
    &middot; Restdauer ~<span id="bfeta">–</span> &middot; <span id="bfnew">0</span> neue Artikel / <span id="bfrel">0</span> dt. Treffer</div>
    <div id="bfsrv"></div>
  </div></div>
</div>

<div class="grid" id="cards"></div>
<div class="two">
<div class="card">
  <div class="k">Gruppen</div>
  <table><thead><tr><th>Gruppe</th><th>Tiefe auf</th><th>Live-Scan</th><th>Releases</th><th>abrufbar</th></tr></thead>
  <tbody id="grps"></tbody></table>
</div>
<div class="card">
  <div class="k">Letzte Läufe</div>
  <table><thead><tr><th>Job</th><th>Start</th><th>Dauer</th><th></th><th>Info</th></tr></thead>
  <tbody id="runs"></tbody></table>
</div>
</div>
<div class="card">
  <div class="k">Neueste abrufbare Releases</div>
  <table><thead><tr><th>Titel</th><th>Gruppe</th><th>Größe</th><th>Datum</th></tr></thead>
  <tbody id="rels"></tbody></table>
</div>
<script>
async function poll(){
  const d = await (await fetch('/data')).json();
  document.getElementById('apiurl').textContent = d.api_url;
  const bf = document.getElementById('bf');
  if (d.backfill){
    bf.style.display='block';
    const p = Math.min(100, d.backfill.done / Math.max(d.backfill.total,1) * 100);
    bfbar.style.width = p.toFixed(1)+'%'; bfpct.textContent = p.toFixed(1);
    bfprog.textContent = d.backfill.done.toLocaleString('de');
    bftot.textContent = d.backfill.total.toLocaleString('de');
    bfnew.textContent = d.backfill.articles_new.toLocaleString('de');
    bfrel.textContent = d.backfill.releases_found.toLocaleString('de');
    const sps = d.backfill.arts_per_s;
    const eta = sps > 0 ? Math.round((d.backfill.total - d.backfill.done)/sps) : null;
    bfeta.textContent = eta === null ? '–' : eta > 5400 ? (eta/3600).toFixed(1)+' h' : Math.round(eta/60)+' min';
    bfsrv.innerHTML = (d.backfill.servers || []).map(s => {
      const sp = Math.min(100, s.done / Math.max(s.total,1) * 100);
      return `<div class="srv"><div>${s.name}${s.active ? '' : ' <span class="mut">(fertig)</span>'}</div>
        <div class="bar"><div style="width:${sp.toFixed(1)}%"></div></div>
        <div>${sp.toFixed(1)}% · ${Math.round(s.rate).toLocaleString('de')}/s · ${s.new.toLocaleString('de')} neu</div></div>`;
    }).join('');
  } else bf.style.display='none';
  grps.innerHTML = (d.groups || []).map(g =>
    `<tr><td>${g.g}</td><td class="mut">${g.srv}</td><td class="mut">${g.live}</td><td>${g.rel}</td><td>${g.vis}</td></tr>`).join('');
  runs.innerHTML = (d.runs || []).map(r =>
    `<tr><td>${r.job}</td><td class="mut">${r.start}</td><td class="mut">${r.dur}</td>
     <td class="${r.ok === null ? 'run' : r.ok ? 'ok' : 'err'}">${r.ok === null ? '…' : r.ok ? '✓' : '✗'}</td>
     <td class="mut">${r.info}</td></tr>`).join('') || '<tr><td class="mut" colspan="5">noch keine</td></tr>';
  cards.innerHTML = d.cards.map(c =>
    `<div class="card"><div class="k">${c.k}</div><div class="v">${c.v}</div><div class="s">${c.s||''}</div></div>`).join('');
  rels.innerHTML = d.releases.map(r =>
    `<tr><td>${r.t}</td><td class="mut">${r.g}</td><td>${r.s}</td><td class="mut">${r.d}</td></tr>`).join('');
}
poll(); setInterval(poll, 2000);
</script></body></html>"""


def _ro():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _opt(c, sql, args=()):
    """Abfrage auf Tabellen, die es in älteren DBs evtl. noch nicht gibt (read-only: kein Anlegen)."""
    try:
        return c.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return []


def data():
    c = _ro()
    try:
        now = int(time.time())
        n_rel = c.execute("SELECT COUNT(*) FROM releases").fetchone()[0]
        n_art = c.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        n_vis = c.execute(f"SELECT COUNT(*) FROM releases WHERE {db.VISIBLE_SQL}",
                          db.visible_args()).fetchone()[0]
        # Warum nicht sichtbar? (gleiche Schwellen wie die API)
        n_unnamed, n_incomplete, n_small = c.execute(
            "SELECT SUM(title=''), SUM(title!='' AND complete<?), "
            "SUM(title!='' AND complete>=? AND size>0 AND size<?) FROM releases",
            (config.MIN_COMPLETE, config.MIN_COMPLETE, config.MIN_SIZE_MB * 1_000_000)).fetchone()
        n_24 = c.execute("SELECT COUNT(*) FROM releases WHERE posted>?", (now - 86400,)).fetchone()[0]
        pc, ps, free = (c.execute(f"PRAGMA {p}").fetchone()[0] for p in ("page_count", "page_size", "freelist_count"))
        db_mb, free_mb = pc * ps / 1e6, free * ps / 1e6
        bf = None
        row = c.execute("SELECT * FROM bf_state WHERE id=1").fetchone()
        if row and now - row["updated"] < 600:  # läuft (oder lief vor <10 min)
            dt = max(row["updated"] - row["started"], 1)
            bf = {"total": row["total"], "done": row["done"], "articles_new": row["articles_new"],
                  "releases_found": row["releases_found"], "arts_per_s": row["done"] / dt,
                  "updated": row["updated"], "servers": []}
            for p in _opt(c, "SELECT * FROM bf_progress ORDER BY name"):
                pdt = max(p["updated"] - p["started"], 1)
                bf["servers"].append({"name": p["name"], "total": p["total"], "done": p["done"],
                                      "new": p["articles_new"], "hits": p["hits"], "rate": p["done"] / pdt,
                                      "active": now - p["updated"] < 120})
        rels = c.execute(
            f"SELECT title, grp, size, posted FROM releases WHERE {db.VISIBLE_SQL}"
            " ORDER BY posted DESC, id DESC LIMIT 25", db.visible_args()).fetchall()
        fmt = lambda n: f"{n or 0:,}".replace(",", ".")
        when = lambda t: time.strftime("%d.%m. %H:%M", time.localtime(t)) if t else "–"
        short = lambda g: g.replace("alt.binaries.", "a.b.")
        # Gruppen: Server im Tiefen-Backfill, letzter Live-Scan, Releases / abrufbar
        per_grp = {r[0]: (r[1], r[2]) for r in c.execute(
            f"SELECT grp, COUNT(*), SUM({db.VISIBLE_SQL}) FROM releases GROUP BY grp", db.visible_args())}
        live = {r[0]: r[1] for r in c.execute("SELECT grp, updated FROM state")}
        try:
            mapping = backfill.assign(config.groups())
        except Exception:
            mapping = {}
        groups = [{"g": short(g), "srv": mapping[g]["name"] if g in mapping else "–",
                   "live": when(live.get(g)), "rel": fmt(per_grp.get(g, (0, 0))[0]),
                   "vis": fmt(per_grp.get(g, (0, 0))[1])} for g in config.groups()]
        runs = [{"job": r["job"], "start": when(r["started"]),
                 "dur": f"{(r['finished'] - r['started']) / 60:.0f} min" if r["finished"] else "läuft",
                 "ok": r["ok"], "info": html.escape(r["info"] or "")}
                for r in _opt(c, "SELECT * FROM runs ORDER BY id DESC LIMIT 8")]
        n_tmdb = _opt(c, "SELECT COUNT(*) AS n FROM tmdb_cache")
        servers = config.servers()
        out = {
            "api_url": f"http://<SERVER-IP>:{config.LISTEN_PORT}/api",
            "backfill": bf,
            "groups": groups,
            "runs": runs,
            "cards": [
                {"k": "Releases gesamt", "v": f"{n_rel:,}".replace(",", "."),
                 "s": f"{n_24:,} in den letzten 24 h".replace(",", ".")},
                {"k": "Abrufbar (wie API)", "v": fmt(n_vis),
                 "s": f"≥{config.MIN_COMPLETE:.0%}, ≥{config.MIN_SIZE_MB} MB · ausgeblendet: "
                      f"{fmt(n_unnamed)} unbenannt, {fmt(n_incomplete)} unvollständig, {fmt(n_small)} zu klein"},
                {"k": "Artikel (Segmente)", "v": f"{n_art:,}".replace(",", ".")},
                {"k": "Datenbank", "v": f"{db_mb - free_mb:.0f} MB belegt",
                 "s": f"Datei {db_mb:.0f} MB, davon {free_mb:.0f} MB frei (wird wiederverwendet; VACUUM verkleinert)"},
                {"k": "Usenet-Server", "v": str(len(servers)),
                 "s": " · ".join(f"{s['name']} ({s['connections']} Verb.)" for s in servers)},
                {"k": "TMDB (ID-Suche)", "v": "aktiv" if config.TMDB_API_KEY else "aus",
                 "s": f"{fmt(n_tmdb[0]['n'] if n_tmdb else 0)} IDs im Cache"},
            ],
            "releases": [
                {"t": html.escape(r["title"][:80]),
                 "g": html.escape(r["grp"].replace("alt.binaries.", "a.b.")),
                 "s": f"{r['size']/1e9:.2f} GB" if r["size"] > 1e8 else f"{r['size']/1e6:.0f} MB",
                 "d": time.strftime("%d.%m. %H:%M", time.localtime(r["posted"] or 0))}
                for r in rels
            ],
        }
        return out
    finally:
        c.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "DeutschIndexerStatus/1.0"

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.address_string(), fmt % args)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            body = PAGE.encode()
            ctype = "text/html; charset=utf-8"
        elif url.path == "/data":
            body = json.dumps(data()).encode()
            ctype = "application/json; charset=utf-8"
        elif url.path == "/health":
            body, ctype = b"ok", "text/plain"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main():
    config.setup_logging()
    host = os.environ.get("STATUS_HOST", "0.0.0.0")
    port = int(os.environ.get("STATUS_PORT", "8080"))
    srv = ThreadingHTTPServer((host, port), Handler)
    log.info("Status-Dashboard auf %s:%d", host, port)
    srv.serve_forever()


if __name__ == "__main__":
    main()

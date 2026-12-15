import csv
import io
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Flask, Response, jsonify, request

app = Flask(__name__)
DATABASE = os.environ.get("RFID_DB_FILE", "museo.db")
API_KEY = os.environ.get("RFID_API_KEY", "")
DASH_USER = os.environ.get("RFID_DASH_USER", "museo")
DASH_PASSWORD = os.environ.get("RFID_DASH_PASSWORD", "admin")
READER_ROOMS = {
    "ESP32_SALA_A": "Sala A",
    "ESP32_SALA_B": "Sala B",
    "ESP32_SALA_C": "Sala C",
}
EVENT_TYPES = {"ENTRATA_NEL_RAGGIO", "USCITA_DAL_RAGGIO"}
ROME = ZoneInfo("Europe/Rome")

SENSORI_DEFAULT = {
    "modo": "manuale",                 # "manuale" | "programmato"
    "acceso": True,                    # usato solo in modalita' manuale
    "da": "09:00",                     # accensione programmata (HH:MM)
    "a": "18:00",                      # spegnimento programmato (HH:MM)
    "giorni": [0, 1, 2, 3, 4, 5, 6],   # 0 = lunedi' ... 6 = domenica
}


def connect():
    connection = sqlite3.connect(DATABASE, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS eventi (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ricevuto_utc TEXT NOT NULL,
                lettore TEXT NOT NULL,
                sala TEXT NOT NULL,
                evento TEXT NOT NULL,
                epc TEXT NOT NULL,
                rssi INTEGER NOT NULL,
                tempo_ms INTEGER NOT NULL,
                boot_id TEXT NOT NULL,
                UNIQUE(lettore, boot_id, evento, epc, tempo_ms)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS impostazioni (
                chiave TEXT PRIMARY KEY,
                valore TEXT NOT NULL
            )
        """)


init_db()


def api_authorized():
    candidate = request.headers.get("X-API-Key", "")
    return bool(API_KEY) and secrets.compare_digest(candidate, API_KEY)


def dashboard_authorized():
    credentials = request.authorization
    return (bool(DASH_PASSWORD) and credentials is not None
            and secrets.compare_digest(credentials.username or "", DASH_USER)
            and secrets.compare_digest(credentials.password or "", DASH_PASSWORD))


def local_time(utc_text):
    return datetime.fromisoformat(utc_text).astimezone(ROME).strftime("%d/%m/%Y %H:%M:%S")


def load_sensori():
    config = dict(SENSORI_DEFAULT)
    with connect() as db:
        row = db.execute(
            "SELECT valore FROM impostazioni WHERE chiave = 'sensori'").fetchone()
    if row is not None:
        try:
            saved = json.loads(row["valore"])
            if isinstance(saved, dict):
                config.update({k: v for k, v in saved.items() if k in config})
        except ValueError:
            pass
    return config


def save_sensori(config):
    with connect() as db:
        db.execute("INSERT OR REPLACE INTO impostazioni (chiave, valore) VALUES ('sensori', ?)",
                   (json.dumps(config),))


def sensori_attivi(config=None):
    """True se in questo momento i sensori devono registrare eventi."""
    config = config or load_sensori()
    if config["modo"] == "manuale":
        return bool(config["acceso"])
    now = datetime.now(ROME)
    if now.weekday() not in config["giorni"]:
        return False
    t = now.strftime("%H:%M")
    if config["da"] <= config["a"]:
        return config["da"] <= t < config["a"]
    return t >= config["da"] or t < config["a"]  # programma a cavallo della mezzanotte


def valid_time(text):
    try:
        datetime.strptime(text, "%H:%M")
        return True
    except (ValueError, TypeError):
        return False


@app.get("/health")
def health():
    return jsonify(ok=True, servizio="museo-rfid-demo")


@app.post("/api/eventi")
def receive_event():
    if not api_authorized():
        return jsonify(errore="Chiave API mancante o errata"), 401
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(errore="Serve un JSON valido"), 400

    reader = data.get("lettore", "")
    event = data.get("evento", "")
    epc = data.get("epc", "")
    boot_id = data.get("boot_id", "")
    try:
        rssi = int(data["rssi"])
        time_ms = int(data["tempo_ms"])
    except (ValueError, TypeError, KeyError):
        return jsonify(errore="rssi o tempo_ms non valido"), 400
    if (reader not in READER_ROOMS or event not in EVENT_TYPES
            or not isinstance(epc, str) or re.fullmatch(r"[A-Fa-f0-9]{8,64}", epc) is None
            or not isinstance(boot_id, str) or re.fullmatch(r"[a-fA-F0-9]{1,16}", boot_id) is None
            or not -150 <= rssi <= 10 or not 0 <= time_ms <= 2**32 - 1):
        return jsonify(errore="Dati evento non validi"), 400

    # Sensori spenti: evento scartato, ma risposta 200 cosi' i lettori non ritentano.
    if not sensori_attivi():
        return jsonify(ok=True, nuovo=False, ignorato=True), 200

    now = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        result = db.execute("""
            INSERT OR IGNORE INTO eventi
            (ricevuto_utc, lettore, sala, evento, epc, rssi, tempo_ms, boot_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (now, reader, READER_ROOMS[reader], event, epc, rssi, time_ms, boot_id))
        inserted = result.rowcount == 1
    return jsonify(ok=True, nuovo=inserted), (201 if inserted else 200)


@app.get("/api/sensori")
def get_sensori():
    if not dashboard_authorized():
        return jsonify(errore="Accesso riservato"), 401
    config = load_sensori()
    config["attivo"] = sensori_attivi(config)
    return jsonify(config)


@app.get("/api/sensori/stato")
def stato_sensori_lettori():
    """Usata dagli ESP32 (con chiave API) per sapere se devono leggere o restare spenti."""
    if not api_authorized():
        return jsonify(errore="Chiave API mancante o errata"), 401
    return jsonify(attivo=sensori_attivi())


@app.post("/api/sensori")
def set_sensori():
    if not dashboard_authorized():
        return jsonify(errore="Accesso riservato"), 401
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(errore="Serve un JSON valido"), 400
    config = load_sensori()
    if "modo" in data:
        if data["modo"] not in ("manuale", "programmato"):
            return jsonify(errore="Modalita' non valida"), 400
        config["modo"] = data["modo"]
    if "acceso" in data:
        config["acceso"] = bool(data["acceso"])
    for key in ("da", "a"):
        if key in data:
            if not valid_time(data[key]):
                return jsonify(errore="Orario non valido (usa HH:MM)"), 400
            config[key] = data[key]
    if "giorni" in data:
        days = data["giorni"]
        if (not isinstance(days, list)
                or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6
                           for d in days)):
            return jsonify(errore="Giorni non validi"), 400
        config["giorni"] = sorted(set(days))
    save_sensori(config)
    config["attivo"] = sensori_attivi(config)
    return jsonify(config)


@app.get("/api/dati")
def dati_dashboard():
    """Tutto cio' che serve alla dashboard in una sola chiamata JSON."""
    if not dashboard_authorized():
        return jsonify(errore="Accesso riservato"), 401
    now = datetime.now(timezone.utc)
    inizio_oggi = datetime.now(ROME).replace(hour=0, minute=0, second=0, microsecond=0)
    with connect() as db:
        recent = [dict(r) for r in db.execute(
            "SELECT id, ricevuto_utc, sala, evento, epc, rssi FROM eventi "
            "ORDER BY id DESC LIMIT 300").fetchall()]
        totale = db.execute("SELECT COUNT(*) FROM eventi").fetchone()[0]
        oggi = db.execute("SELECT COUNT(*) FROM eventi WHERE ricevuto_utc >= ?",
                          (inizio_oggi.astimezone(timezone.utc).isoformat(),)).fetchone()[0]
        serie_raw = db.execute("SELECT ricevuto_utc FROM eventi WHERE ricevuto_utc >= ?",
                               ((now - timedelta(minutes=30)).isoformat(),)).fetchall()

    serie = [0] * 30  # ultimi 30 minuti, l'ultimo elemento e' il minuto corrente
    for row in serie_raw:
        eta = int((now - datetime.fromisoformat(row[0])).total_seconds() // 60)
        if 0 <= eta < 30:
            serie[29 - eta] += 1

    visitatori, visti = [], set()
    sale = {nome: {"presenti": 0, "epc": []} for nome in READER_ROOMS.values()}
    for item in recent:
        item["ora"] = local_time(item["ricevuto_utc"])
        if item["epc"] not in visti:
            visti.add(item["epc"])
            visitatori.append(item)
            if item["evento"] == "ENTRATA_NEL_RAGGIO" and item["sala"] in sale:
                sale[item["sala"]]["presenti"] += 1
                sale[item["sala"]]["epc"].append(
                    {"epc": item["epc"], "ts": item["ricevuto_utc"]})
    return jsonify(ora_server=now.isoformat(), totale=totale, oggi=oggi,
                   serie=serie, sale=sale, visitatori=visitatori, eventi=recent[:100])


@app.get("/api/export.csv")
def esporta_csv():
    if not dashboard_authorized():
        return Response("Accesso riservato", status=401)
    with connect() as db:
        rows = db.execute("SELECT * FROM eventi ORDER BY id DESC LIMIT 5000").fetchall()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["ora_italia", "epc", "sala", "evento", "rssi"])
    for r in rows:
        writer.writerow([local_time(r["ricevuto_utc"]), r["epc"], r["sala"], r["evento"], r["rssi"]])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=museo-eventi.csv"})


DASHBOARD_HTML = r"""<!doctype html>
<html lang="it" data-tema="chiaro">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Museo RFID – Sala di controllo</title>
<style>
:root{
  --sfondo:#e8ebe9;--carta:#f7f8f7;--ink:#17212b;--tenue:#596672;--linea:#d2d8d5;--rialzo:#eef1ef;
  --ok:#16756a;--ok-bg:#d2ebe6;--ko:#9a4a3a;--ko-bg:#f2ddd7;
  --sa:#b6811f;--sb:#16756a;--sc:#4b4fa6;
  --serif:"Iowan Old Style","Palatino Linotype",Palatino,Georgia,serif;
  --sans:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
  --mono:ui-monospace,Consolas,"SF Mono",monospace;
}
[data-tema=scuro]{
  --sfondo:#0f1519;--carta:#172027;--ink:#e6ebe9;--tenue:#93a1aa;--linea:#2a3741;--rialzo:#1d2830;
  --ok:#4fc3b1;--ok-bg:#16403b;--ko:#e59a89;--ko-bg:#40241d;--sa:#e0aa4a;--sb:#4fc3b1;--sc:#8e92e6;
}
*{box-sizing:border-box}
html{color-scheme:light}[data-tema=scuro]{color-scheme:dark}
body{margin:0;background:var(--sfondo);color:var(--ink);font:16px/1.5 var(--sans);transition:background .25s,color .25s}
main{max-width:1180px;margin:0 auto;padding:32px 20px 72px}
h1{font:600 2.5rem/1.05 var(--serif);letter-spacing:-.015em;margin:0}
h2{font:600 1.2rem/1.2 var(--serif);margin:0}
p{margin:0}.muted{color:var(--tenue)}
header{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-end;justify-content:space-between;margin-bottom:26px}
header p{max-width:60ch;margin-top:8px}
.azioni{display:flex;gap:8px;flex-wrap:wrap}
.panel{background:var(--carta);border:1px solid var(--linea);border-radius:12px;padding:22px}
.stack{display:grid;gap:20px}
.due{display:grid;grid-template-columns:1.7fr 1fr;gap:20px;align-items:start}
@media(max-width:860px){.due{grid-template-columns:1fr}h1{font-size:1.9rem}}
.btn{font:inherit;font-size:.92rem;padding:8px 15px;border-radius:8px;border:1px solid var(--ink);background:var(--ink);color:var(--carta);cursor:pointer;text-decoration:none;display:inline-block}
.btn.sec{background:transparent;color:var(--ink);border-color:var(--linea)}
.btn:hover{opacity:.85}
:is(button,select,input,a):focus-visible{outline:2px solid var(--ok);outline-offset:2px}

/* numeri chiave */
.kpi{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
@media(max-width:700px){.kpi{grid-template-columns:repeat(2,1fr)}}
.kpi div{border-left:3px solid var(--linea);padding:2px 0 2px 14px}
.kpi b{display:block;font:600 2rem/1.1 var(--serif);font-variant-numeric:tabular-nums}
.kpi span{font-size:.85rem;color:var(--tenue)}
#spark{display:block;width:100%;height:64px;margin-top:16px}

/* planimetria: l'elemento centrale della pagina */
.pianta{display:grid;grid-template-columns:repeat(3,1fr);gap:0;margin-top:16px;border:2px solid var(--ink);border-radius:10px;overflow:hidden}
@media(max-width:620px){.pianta{grid-template-columns:1fr}}
.sala{--c:var(--sa);min-height:230px;padding:14px;position:relative;border-left:2px solid var(--ink);background:
  linear-gradient(color-mix(in srgb,var(--c) 9%,transparent),color-mix(in srgb,var(--c) 3%,transparent));
  cursor:pointer;transition:background .2s}
.sala:first-child{border-left:0}
@media(max-width:620px){.sala{border-left:0;border-top:2px solid var(--ink);min-height:150px}.sala:first-child{border-top:0}}
.sala[data-sala="Sala B"]{--c:var(--sb)}.sala[data-sala="Sala C"]{--c:var(--sc)}
.sala[aria-pressed=true]{background:color-mix(in srgb,var(--c) 20%,transparent)}
.sala h3{margin:0;font:600 1rem var(--serif);display:flex;justify-content:space-between;align-items:baseline}
.sala .n{font:600 2.2rem/1 var(--serif);color:var(--c);font-variant-numeric:tabular-nums}
.sala small{color:var(--tenue)}
.punti{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}
.punto{font:.72rem var(--mono);padding:3px 7px;border-radius:20px;background:var(--c);color:#fff;animation:entra .5s}
[data-tema=scuro] .punto{color:#0f1519}
.punto.fresco{box-shadow:0 0 0 0 var(--c);animation:entra .5s,onda 1.6s ease-out 3}
@keyframes entra{from{transform:scale(.3);opacity:0}}
@keyframes onda{to{box-shadow:0 0 0 10px transparent}}
.vuota{color:var(--tenue);font-size:.88rem;margin-top:12px}

/* sensori */
.stato{display:flex;align-items:center;gap:14px}.stato>div{flex:1;min-width:0}
.dot{width:14px;height:14px;border-radius:50%;background:var(--tenue);flex:none}
[data-stato=acceso] .dot{background:var(--ok);animation:batti 2s ease-out infinite}
[data-stato=spento] .dot{background:var(--ko)}
@keyframes batti{to{box-shadow:0 0 0 12px transparent}}
[data-stato=acceso] .dot{box-shadow:0 0 0 0 var(--ok)}
.switch{position:relative;width:58px;height:32px;border-radius:32px;border:0;background:var(--ko);cursor:pointer;flex:none;transition:background .2s}
.switch span{position:absolute;top:4px;left:4px;width:24px;height:24px;border-radius:50%;background:#fff;transition:transform .2s}
.switch[aria-checked=true]{background:var(--ok)}.switch[aria-checked=true] span{transform:translateX(26px)}
.switch:disabled{opacity:.45;cursor:not-allowed}
.modo{display:inline-flex;margin-top:16px;border:1px solid var(--linea);border-radius:8px;overflow:hidden}
.modo button{border:0;background:transparent;padding:8px 16px;font:inherit;cursor:pointer;color:var(--tenue)}
.modo button+button{border-left:1px solid var(--linea)}
.modo button[aria-pressed=true]{background:var(--ink);color:var(--carta)}
#programma{margin-top:16px;padding-top:16px;border-top:1px solid var(--linea)}
.riga{display:flex;flex-wrap:wrap;gap:14px;align-items:end;margin-bottom:12px}
label,legend{font-size:.85rem;color:var(--tenue)}
input[type=time],input[type=search],select{display:block;margin-top:4px;padding:8px 10px;font:inherit;border:1px solid var(--linea);border-radius:8px;background:var(--rialzo);color:var(--ink)}
fieldset{border:0;padding:0;margin:0 0 12px}
.giorni{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.giorni label{color:var(--ink)}.giorni input{position:absolute;opacity:0}
.giorni span{display:block;padding:6px 11px;border:1px solid var(--linea);border-radius:8px;cursor:pointer;font-size:.9rem;background:var(--rialzo)}
.giorni input:checked+span{background:var(--ok-bg);border-color:var(--ok);color:var(--ok)}
.giorni input:focus-visible+span{outline:2px solid var(--ok);outline-offset:2px}
#msg{margin-top:10px;min-height:1.4em;font-size:.9rem}#msg.errore{color:var(--ko)}
.agg{font-size:.9rem;color:var(--tenue);margin-top:12px}.agg strong{color:var(--ink);font-variant-numeric:tabular-nums}

/* tabelle */
.testa{display:flex;flex-wrap:wrap;gap:12px;justify-content:space-between;align-items:end}
.scroll{overflow:auto;max-height:460px;margin-top:12px;border-radius:8px}
table{width:100%;border-collapse:collapse;min-width:540px}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--linea);font-size:.92rem;font-variant-numeric:tabular-nums}
th{font-weight:600;color:var(--tenue);font-size:.82rem;background:var(--rialzo);position:sticky;top:0;z-index:1}
tbody tr:hover{background:var(--rialzo)}
td.epc{font:.85rem var(--mono)}
tr.nuovo td{animation:lampo 2.4s ease-out}
@keyframes lampo{from{background:var(--ok-bg)}}
.pill{display:inline-block;border-radius:20px;padding:2px 11px;font-size:.82rem;background:var(--ok-bg);color:var(--ok)}
.pill.fuori{background:var(--rialzo);color:var(--tenue)}
.vuoto{color:var(--tenue);text-align:center;padding:26px}
.tag{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;background:var(--sa)}
.tag.b{background:var(--sb)}.tag.c{background:var(--sc)}

/* notifiche */
#toasts{position:fixed;right:16px;bottom:16px;display:grid;gap:8px;z-index:10}
.toast{background:var(--ink);color:var(--carta);padding:10px 16px;border-radius:10px;font-size:.9rem;animation:entra .3s;max-width:300px}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style></head><body><main>

<header>
  <div>
    <h1>Museo RFID</h1>
    <p class="muted">Simulazione con dati fittizi. La sala indica l’ultimo evento ricevuto, non una posizione garantita.</p>
  </div>
  <div class="azioni">
    <a class="btn sec" href="/api/export.csv" download>Scarica CSV</a>
    <button class="btn sec" id="tema" type="button" aria-label="Cambia tema">Tema scuro</button>
  </div>
</header>

<div class="stack">
<section class="panel" aria-labelledby="t-pianta">
  <div class="testa"><h2 id="t-pianta">Chi c’è in ogni sala</h2><span class="muted" id="filtro-info">Tocca una sala per filtrare le tabelle</span></div>
  <div class="pianta" id="pianta"></div>
  <div class="kpi" style="margin-top:22px">
    <div><b id="k-presenti">0</b><span>biglietti rilevati ora</span></div>
    <div><b id="k-biglietti">0</b><span>biglietti visti di recente</span></div>
    <div><b id="k-oggi">0</b><span>eventi oggi</span></div>
    <div><b id="k-totale">0</b><span>eventi totali</span></div>
  </div>
  <svg id="spark" viewBox="0 0 300 64" preserveAspectRatio="none" role="img" aria-label="Eventi al minuto negli ultimi 30 minuti"></svg>
  <p class="muted" style="font-size:.82rem">Eventi al minuto, ultimi 30 minuti.</p>
</section>

<div class="due">
  <section class="panel" id="pannello-sensori" data-stato="sconosciuto" aria-labelledby="t-sensori">
    <div class="stato">
      <span class="dot" aria-hidden="true"></span>
      <div><h2 id="t-sensori"><span id="stato-titolo">Controllo sensori in corso</span></h2><p id="stato-sotto" class="muted"></p></div>
      <button id="interruttore" class="switch" role="switch" aria-checked="false" aria-label="Accendi o spegni i sensori" disabled><span></span></button>
    </div>
    <div class="modo" role="group" aria-label="Modalità di controllo">
      <button type="button" data-modo="manuale" aria-pressed="true">Manuale</button>
      <button type="button" data-modo="programmato" aria-pressed="false">Programmato</button>
    </div>
    <form id="programma" hidden>
      <div class="riga">
        <label>Accendi alle<input type="time" id="da" value="09:00" required></label>
        <label>Spegni alle<input type="time" id="a" value="18:00" required></label>
      </div>
      <fieldset><legend>Giorni attivi</legend><div class="giorni" id="giorni"></div></fieldset>
      <button class="btn" type="submit">Salva programma</button>
    </form>
    <p id="msg" role="status"></p>
  </section>

  <section class="panel" aria-labelledby="t-agg">
    <h2 id="t-agg">Aggiornamento</h2>
    <div class="riga" style="margin-top:12px;margin-bottom:0">
      <label>Ogni
        <select id="intervallo">
          <option value="0">Solo manuale</option><option value="2">2 secondi</option>
          <option value="5" selected>5 secondi</option><option value="10">10 secondi</option>
          <option value="30">30 secondi</option><option value="60">1 minuto</option>
        </select>
      </label>
      <button class="btn sec" id="aggiorna-ora" type="button">Aggiorna ora</button>
    </div>
    <p class="agg" id="agg-info" role="status"></p>
    <p class="agg">Scorciatoia: premi <strong>R</strong> per aggiornare.</p>
  </section>
</div>

<section class="panel">
  <div class="testa">
    <h2>Ultima zona per biglietto</h2>
    <label>Cerca biglietto o sala<input type="search" id="cerca" placeholder="es. A1B2 o Sala B"></label>
  </div>
  <div class="scroll"><table>
    <thead><tr><th>Biglietto (EPC)</th><th>Ultima zona</th><th>Stato</th><th>Visto</th></tr></thead>
    <tbody id="corpo-visitatori"></tbody>
  </table></div>
</section>

<section class="panel">
  <h2>Cronologia eventi</h2>
  <div class="scroll"><table>
    <thead><tr><th>Ora (Italia)</th><th>EPC</th><th>Sala</th><th>Evento</th><th>RSSI</th></tr></thead>
    <tbody id="corpo-eventi"></tbody>
  </table></div>
</section>
</div>
</main>
<div id="toasts" aria-live="polite"></div>

<script>
(function(){
  "use strict";
  var $ = function(s){ return document.querySelector(s); };
  var NOMI = ["Lun","Mar","Mer","Gio","Ven","Sab","Dom"];
  var SALE = ["Sala A","Sala B","Sala C"];
  var st = {dati:null, sala:null, q:"", maxId:null, cfg:null, timer:null, rimasti:0, ogni:5, inCorso:false, ultima:null};

  function esc(s){ return String(s).replace(/[&<>"']/g, function(c){
    return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]; }); }
  function pref(k, v){ try{ if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); }catch(e){} return null; }
  function toast(t){
    var d = document.createElement("div"); d.className = "toast"; d.textContent = t;
    $("#toasts").appendChild(d); setTimeout(function(){ d.remove(); }, 3500);
  }
  function fa(ts){
    var s = Math.max(0, Math.round((Date.now() - new Date(ts).getTime()) / 1000));
    if (s < 60) return s + " s fa";
    if (s < 3600) return Math.floor(s/60) + " min fa";
    return Math.floor(s/3600) + " h fa";
  }
  function classeSala(n){ return n === "Sala B" ? "b" : n === "Sala C" ? "c" : ""; }
  function breve(epc){ return epc.slice(-6).toUpperCase(); }

  function chiama(metodo, url, corpo){
    return fetch(url, {method:metodo, cache:"no-store", credentials:"same-origin",
      headers:{"Content-Type":"application/json"}, body: corpo ? JSON.stringify(corpo) : undefined
    }).then(function(r){
      return r.json().then(function(j){ if (!r.ok) throw new Error(j.errore || "Errore del server"); return j; });
    });
  }

  /* ---------- tema ---------- */
  function setTema(t){
    document.documentElement.setAttribute("data-tema", t);
    $("#tema").textContent = t === "scuro" ? "Tema chiaro" : "Tema scuro";
    pref("museo-tema", t);
  }
  setTema(pref("museo-tema") || (matchMedia("(prefers-color-scheme: dark)").matches ? "scuro" : "chiaro"));
  $("#tema").addEventListener("click", function(){
    setTema(document.documentElement.getAttribute("data-tema") === "scuro" ? "chiaro" : "scuro");
  });

  /* ---------- numeri animati ---------- */
  function conta(el, a){
    var da = Number(el.dataset.v || 0); el.dataset.v = a;
    if (da === a || matchMedia("(prefers-reduced-motion: reduce)").matches){ el.textContent = a.toLocaleString("it-IT"); return; }
    var t0 = performance.now();
    (function passo(t){
      var p = Math.min(1, (t - t0) / 700), e = 1 - Math.pow(1 - p, 3);
      el.textContent = Math.round(da + (a - da) * e).toLocaleString("it-IT");
      if (p < 1) requestAnimationFrame(passo);
    })(t0);
  }

  /* ---------- grafico ---------- */
  function disegnaSerie(s){
    var max = Math.max.apply(null, s.concat([1])), w = 300, h = 64, dx = w / (s.length - 1);
    var pts = s.map(function(v, i){ return [i * dx, h - 4 - (v / max) * (h - 10)]; });
    var linea = pts.map(function(p, i){ return (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1); }).join(" ");
    $("#spark").innerHTML =
      '<path d="' + linea + ' L' + w + ' ' + h + ' L0 ' + h + 'Z" fill="var(--ok)" opacity=".14"/>' +
      '<path d="' + linea + '" fill="none" stroke="var(--ok)" stroke-width="2" vector-effect="non-scaling-stroke"/>';
  }

  /* ---------- planimetria ---------- */
  function disegnaPianta(d){
    $("#pianta").innerHTML = SALE.map(function(nome){
      var s = d.sale[nome] || {presenti:0, epc:[]};
      var punti = s.epc.slice(0, 14).map(function(p){
        var fresco = Date.now() - new Date(p.ts).getTime() < 15000;
        return '<span class="punto' + (fresco ? " fresco" : "") + '" title="' + esc(p.epc) + '">' + esc(breve(p.epc)) + "</span>";
      }).join("");
      var piu = s.epc.length > 14 ? '<span class="vuota">+' + (s.epc.length - 14) + "</span>" : "";
      return '<button type="button" class="sala" data-sala="' + nome + '" aria-pressed="' + (st.sala === nome) + '" style="border-top:0;border-right:0;border-bottom:0;font:inherit;color:inherit;text-align:left">' +
        "<h3>" + nome + '<span class="n">' + s.presenti + "</span></h3><small>" + (s.presenti === 1 ? "biglietto rilevato" : "biglietti rilevati") + "</small>" +
        '<div class="punti">' + (punti + piu || '<span class="vuota">Nessuno rilevato</span>') + "</div></button>";
    }).join("");
  }
  $("#pianta").addEventListener("click", function(ev){
    var b = ev.target.closest(".sala"); if (!b) return;
    st.sala = st.sala === b.dataset.sala ? null : b.dataset.sala;
    $("#filtro-info").textContent = st.sala ? "Filtro attivo: " + st.sala + " (tocca di nuovo per toglierlo)" : "Tocca una sala per filtrare le tabelle";
    if (st.dati) mostra(st.dati, true);
  });
  $("#cerca").addEventListener("input", function(){ st.q = this.value.trim().toLowerCase(); if (st.dati) mostra(st.dati, true); });

  /* ---------- tabelle ---------- */
  function passa(r){
    if (st.sala && r.sala !== st.sala) return false;
    return !st.q || (r.epc + " " + r.sala).toLowerCase().indexOf(st.q) !== -1;
  }
  function mostra(d, soloFiltro){
    st.dati = d;
    var nuovi = 0;
    if (!soloFiltro){
      var top = d.eventi.length ? d.eventi[0].id : 0;
      if (st.maxId !== null) nuovi = d.eventi.filter(function(e){ return e.id > st.maxId; }).length;
      var prec = st.maxId; st.maxId = top;
      d.eventi.forEach(function(e){ e._nuovo = prec !== null && e.id > prec; });
      if (nuovi) toast(nuovi === 1 ? "Nuovo evento ricevuto" : nuovi + " nuovi eventi ricevuti");
      var presenti = SALE.reduce(function(n, s){ return n + (d.sale[s] ? d.sale[s].presenti : 0); }, 0);
      conta($("#k-presenti"), presenti); conta($("#k-biglietti"), d.visitatori.length);
      conta($("#k-oggi"), d.oggi); conta($("#k-totale"), d.totale);
      disegnaSerie(d.serie); disegnaPianta(d);
    }
    var v = d.visitatori.filter(passa);
    $("#corpo-visitatori").innerHTML = v.length ? v.map(function(r){
      var dentro = r.evento === "ENTRATA_NEL_RAGGIO";
      return '<tr><td class="epc">' + esc(r.epc) + '</td><td><span class="tag ' + classeSala(r.sala) + '"></span>' + esc(r.sala) +
        '</td><td><span class="pill' + (dentro ? "" : " fuori") + '">' + (dentro ? "Rilevato" : "Fuori portata") +
        '</span></td><td title="' + esc(r.ora) + '">' + fa(r.ricevuto_utc) + "</td></tr>";
    }).join("") : '<tr><td colspan="4" class="vuoto">' + (d.visitatori.length ? "Nessun risultato con questo filtro" : "Nessun evento ricevuto. Appena un lettore invia dati compariranno qui.") + "</td></tr>";
    var e = d.eventi.filter(passa);
    $("#corpo-eventi").innerHTML = e.length ? e.map(function(r){
      return '<tr class="' + (r._nuovo ? "nuovo" : "") + '"><td>' + esc(r.ora) + '</td><td class="epc">' + esc(r.epc) +
        '</td><td><span class="tag ' + classeSala(r.sala) + '"></span>' + esc(r.sala) + "</td><td>" +
        (r.evento === "ENTRATA_NEL_RAGGIO" ? "Entrata nel raggio" : "Uscita dal raggio") + "</td><td>" + esc(r.rssi) + " dBm</td></tr>";
    }).join("") : '<tr><td colspan="5" class="vuoto">Nessun evento da mostrare</td></tr>';
  }

  /* ---------- sensori ---------- */
  function msg(t, err){ var m = $("#msg"); m.textContent = t || ""; m.className = err ? "errore" : ""; }
  function giorniTesto(g){ return g.length === 7 ? "tutti i giorni" : g.length ? g.map(function(i){ return NOMI[i]; }).join(", ") : "nessun giorno"; }

  $("#giorni").innerHTML = NOMI.map(function(n, i){
    return '<label><input type="checkbox" value="' + i + '" checked><span>' + n + "</span></label>"; }).join("");

  function mostraSensori(c){
    st.cfg = c;
    var on = !!c.attivo, man = c.modo === "manuale";
    $("#pannello-sensori").setAttribute("data-stato", on ? "acceso" : "spento");
    $("#stato-titolo").textContent = on ? "Sensori accesi" : "Sensori spenti";
    $("#stato-sotto").textContent = man ? "Controllo manuale: nessun orario automatico."
      : "Programma: " + c.da + "–" + c.a + ", " + giorniTesto(c.giorni) + ".";
    var sw = $("#interruttore");
    sw.disabled = !man; sw.setAttribute("aria-checked", String(on));
    sw.title = man ? "" : "In modalità programmata i sensori seguono l’orario. Passa a Manuale per usare l’interruttore.";
    document.querySelectorAll(".modo button").forEach(function(b){ b.setAttribute("aria-pressed", String(b.dataset.modo === c.modo)); });
    $("#programma").hidden = man;
    if (!$("#programma").contains(document.activeElement)){
      $("#da").value = c.da; $("#a").value = c.a;
      document.querySelectorAll("#giorni input").forEach(function(i){ i.checked = c.giorni.indexOf(Number(i.value)) !== -1; });
    }
  }
  function caricaSensori(){
    return chiama("GET", "/api/sensori").then(mostraSensori).catch(function(){
      $("#stato-titolo").textContent = "Controllo sensori non disponibile";
      $("#stato-sotto").textContent = "Il server non risponde all’indirizzo /api/sensori.";
    });
  }
  function salva(parz, ok){
    msg("Salvataggio in corso…");
    return chiama("POST", "/api/sensori", parz).then(function(c){ mostraSensori(c); msg(ok || "Salvato."); })
      .catch(function(e){ msg(e.message, true); });
  }
  $("#interruttore").addEventListener("click", function(){
    if (!st.cfg) return;
    var acc = !st.cfg.attivo;
    salva({modo:"manuale", acceso:acc}, acc ? "Sensori accesi." : "Sensori spenti.");
  });
  document.querySelectorAll(".modo button").forEach(function(b){
    b.addEventListener("click", function(){
      if (st.cfg && st.cfg.modo === b.dataset.modo) return;
      salva({modo:b.dataset.modo}, b.dataset.modo === "manuale" ? "Passato al controllo manuale." : "Programma attivato.");
    });
  });
  $("#programma").addEventListener("submit", function(ev){
    ev.preventDefault();
    var g = Array.prototype.map.call(document.querySelectorAll("#giorni input:checked"), function(i){ return Number(i.value); });
    if (!g.length){ msg("Scegli almeno un giorno.", true); return; }
    salva({modo:"programmato", da:$("#da").value, a:$("#a").value, giorni:g}, "Programma salvato.");
  });

  /* ---------- aggiornamento ---------- */
  function info(extra){
    $("#agg-info").innerHTML = "Ultimo aggiornamento: <strong>" + (st.ultima || "—") + "</strong>" + (extra ? "<br>" + extra : "");
  }
  function aggiorna(){
    if (st.inCorso) return Promise.resolve();
    st.inCorso = true;
    return chiama("GET", "/api/dati").then(function(d){
      mostra(d); st.ultima = new Date().toLocaleTimeString("it-IT"); return caricaSensori();
    }).catch(function(){ info("Aggiornamento non riuscito. Riprovo al prossimo turno."); })
    .then(function(){ st.inCorso = false; st.rimasti = st.ogni; conto(); });
  }
  function conto(){ if (st.ogni > 0 && !st.inCorso) info("Prossimo aggiornamento tra " + st.rimasti + " s"); }
  function avvia(){
    clearInterval(st.timer); st.rimasti = st.ogni;
    if (!st.ogni){ info("Aggiornamento automatico disattivato."); return; }
    conto();
    st.timer = setInterval(function(){
      if (document.hidden) return;              /* tab in background: risparmia richieste */
      st.rimasti -= 1;
      if (st.dati) { /* tiene vivi i "x s fa" senza chiamare il server */ }
      if (st.rimasti <= 0) aggiorna(); else conto();
    }, 1000);
  }
  document.addEventListener("visibilitychange", function(){ if (!document.hidden && st.ogni) aggiorna(); });
  $("#intervallo").addEventListener("change", function(){ st.ogni = Number(this.value); pref("museo-intervallo", this.value); avvia(); });
  $("#aggiorna-ora").addEventListener("click", function(){ aggiorna().then(avvia); });
  document.addEventListener("keydown", function(ev){
    if ((ev.key === "r" || ev.key === "R") && !ev.metaKey && !ev.ctrlKey && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)){
      aggiorna().then(avvia); toast("Dati aggiornati");
    }
  });

  var p = pref("museo-intervallo");
  if (p !== null && document.querySelector('#intervallo option[value="' + p + '"]')) st.ogni = Number(p);
  $("#intervallo").value = String(st.ogni);
  aggiorna().then(avvia);
})();
</script>
</body></html>"""


@app.get("/")
def dashboard():
    if not dashboard_authorized():
        return Response("Accesso riservato alla demo", status=401,
                        headers={"WWW-Authenticate": 'Basic realm="Museo RFID Demo"'})
    return Response(DASHBOARD_HTML, mimetype="text/html")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)

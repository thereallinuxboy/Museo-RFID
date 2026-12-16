"""Sito del Museo: dashboard per gli operatori + API per i lettori RFID (ESP32/Wokwi).

Sostituisce completamente server/app.py:
  - /api/eventi e /api/sensori/stato  -> usati dagli ESP32, protetti da X-API-Key (RFID_API_KEY)
  - /, /api/dati, /api/sensori, /api/export.csv -> dashboard, protetti dal login di Accesso
"""
import csv
import io
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo
from flask import Flask, Response, jsonify, redirect, render_template, request, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.abspath(os.path.join(BASE_DIR, "..", "Server", "museo.db"))
DATABASE = os.environ.get("MUSEO_DB_FILE", DEFAULT_DB)
ACCESSO_URL = os.environ.get("ACCESSO_URL", "http://127.0.0.1:5001")
# Chiave condivisa con gli ESP32 (stessa variabile usata prima da server/app.py)
API_KEY = os.environ.get("RFID_API_KEY", "")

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
    os.makedirs(os.path.dirname(os.path.abspath(DATABASE)), exist_ok=True)
    conn = sqlite3.connect(DATABASE, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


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

SECRET_FILE = os.path.join(os.path.dirname(os.path.abspath(DATABASE)), ".museo_secret")
TOKEN_MAX_AGE = 60  # secondi di validità del link generato dall'accesso


def segreto_condiviso():
    """Stesso segreto usato da Accesso (env MUSEO_SHARED_SECRET o file accanto al DB)."""
    env = os.environ.get("MUSEO_SHARED_SECRET")
    if env:
        return env
    os.makedirs(os.path.dirname(SECRET_FILE), exist_ok=True)
    try:
        fd = os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(SECRET_FILE) as f:
        return f.read().strip()


_segreto = segreto_condiviso()
verificatore = URLSafeTimedSerializer(_segreto, salt="museo-accesso")

app.secret_key = os.environ.get("MUSEO_SECRET_KEY", _segreto + ":sito-museo")
# Nome distinto: i cookie non sono separati per porta, evita conflitti con l'app Accesso
app.config.update(
    SESSION_COOKIE_NAME="sito_museo_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)

# Token già usati (monouso): nonce -> scadenza
_nonce_usati = {}
_nonce_lock = threading.Lock()


def consuma_nonce(nonce):
    ora = time.time()
    with _nonce_lock:
        for n, scad in list(_nonce_usati.items()):
            if scad < ora:
                del _nonce_usati[n]
        if not nonce or nonce in _nonce_usati:
            return False
        _nonce_usati[nonce] = ora + TOKEN_MAX_AGE + 5
        return True


def utente_esiste(utente_id, username):
    try:
        with connect() as db:
            row = db.execute(
                "SELECT ruolo_lavoro FROM utenti WHERE id = ? AND username = ?",
                (utente_id, username),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    return row


def login_richiesto(api=False):
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "utente_id" not in session or utente_esiste(session["utente_id"], session.get("utente")) is None:
                session.clear()
                if api:
                    return jsonify(errore="Non autenticato"), 401
                return redirect(ACCESSO_URL)
            return f(*args, **kwargs)
        return wrapper
    return deco


def local_time(utc_text):
    return datetime.fromisoformat(utc_text).astimezone(ROME).strftime("%d/%m/%Y %H:%M:%S")


@app.get("/entra")
def entra():
    """Riceve il token firmato da Accesso, lo verifica e apre la sessione."""
    token = request.args.get("token") or ""
    session.clear()
    try:
        dati = verificatore.loads(token, max_age=TOKEN_MAX_AGE)
    except (SignatureExpired, BadSignature):
        return redirect(ACCESSO_URL)
    if not isinstance(dati, dict) or not consuma_nonce(dati.get("nonce")):
        return redirect(ACCESSO_URL)
    row = utente_esiste(dati.get("id"), dati.get("username"))
    if row is None:
        return redirect(ACCESSO_URL)
    session.permanent = True
    session["utente_id"] = dati["id"]
    session["utente"] = dati["username"]
    session["ruolo"] = row["ruolo_lavoro"]
    return redirect("/")


@app.get("/esci")
def esci():
    session.clear()
    return redirect(ACCESSO_URL)


@app.get("/")
@login_richiesto()
def sito_museo():
    resp = app.make_response(render_template(
        "dashboard.html",
        utente=session["utente"],
        ruolo=session["ruolo"],
        accesso_url=ACCESSO_URL,
    ))
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------------------
# Sensori (configurazione salvata nel DB)
# ---------------------------------------------------------------------------

def api_authorized():
    """Richieste dagli ESP32: header X-API-Key uguale a RFID_API_KEY."""
    candidate = request.headers.get("X-API-Key", "")
    return bool(API_KEY) and secrets.compare_digest(candidate, API_KEY)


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


# ---------------------------------------------------------------------------
# API per i lettori ESP32 (Wokwi) - protette da chiave API, non dal login
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    return jsonify(ok=True, servizio="museo-rfid")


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


@app.get("/api/sensori/stato")
def stato_sensori_lettori():
    """Usata dagli ESP32 (con chiave API) per sapere se devono leggere o restare spenti."""
    if not api_authorized():
        return jsonify(errore="Chiave API mancante o errata"), 401
    return jsonify(attivo=sensori_attivi())


# ---------------------------------------------------------------------------
# API della dashboard - richiedono il login fatto su Accesso
# ---------------------------------------------------------------------------

@app.get("/api/sensori")
@login_richiesto(api=True)
def get_sensori():
    config = load_sensori()
    config["attivo"] = sensori_attivi(config)
    return jsonify(config)


@app.post("/api/sensori")
@login_richiesto(api=True)
def set_sensori():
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
@login_richiesto(api=True)
def api_dati():
    """Tutto cio' che serve alla dashboard in una sola chiamata JSON."""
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
@login_richiesto(api=True)
def esporta_csv():
    with connect() as db:
        rows = db.execute("SELECT * FROM eventi ORDER BY id DESC LIMIT 5000").fetchall()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["ora_italia", "epc", "sala", "evento", "rssi"])
    for r in rows:
        writer.writerow([local_time(r["ricevuto_utc"]), r["epc"], r["sala"], r["evento"], r["rssi"]])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=museo-eventi.csv"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5002))
    app.run(host="0.0.0.0", port=port, debug=True)

"""Sito del Museo: dashboard per gli operatori + API per i lettori RFID (ESP32/Wokwi).

  - /api/eventi e /api/sensori/stato  -> usati dagli ESP32, protetti da X-API-Key (RFID_API_KEY)
  - /, /api/dati, /api/sensori, /api/export.csv -> dashboard, protetti dal login di Accesso
"""
import csv
import io
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

from flask import Flask, Response, g, jsonify, redirect, render_template, request, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

# Permette di importare condiviso.py anche avviando questo file da solo
RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if RADICE not in sys.path:
    sys.path.insert(0, RADICE)
from condiviso import RUOLI_SENSORI, connect, init_db, opzione_debug, segreto_condiviso, uguali  # noqa: E402

app = Flask(__name__)

ACCESSO_URL = os.environ.get("ACCESSO_URL", "http://127.0.0.1:5001")
# Chiave condivisa con gli ESP32
API_KEY = os.environ.get("RFID_API_KEY", "")

READER_ROOMS = {
    "ESP32_SALA_A": "Sala A",
    "ESP32_SALA_B": "Sala B",
    "ESP32_SALA_C": "Sala C",
}
EVENT_TYPES = {"ENTRATA_NEL_RAGGIO", "USCITA_DAL_RAGGIO"}
BOOT_ID_RE = r"[a-fA-F0-9]{1,16}"
ROME = ZoneInfo("Europe/Rome")

TOKEN_MAX_AGE = 60                      # secondi di validita' del link generato dall'accesso
DURATA_SESSIONE = 8 * 3600              # dopo 8 ore bisogna rifare l'accesso
# I lettori chiedono lo stato dei sensori ogni 15 s: se tacciono da 60 s sono spenti o scollegati.
LETTORE_OFFLINE = timedelta(seconds=60)

SENSORI_DEFAULT = {
    "modo": "manuale",                 # "manuale" | "programmato"
    "acceso": True,                    # usato solo in modalita' manuale
    "da": "09:00",                     # accensione programmata (HH:MM)
    "a": "18:00",                      # spegnimento programmato (HH:MM)
    "giorni": [0, 1, 2, 3, 4, 5, 6],   # 0 = lunedi' ... 6 = domenica
}

init_db()
_segreto = segreto_condiviso()
verificatore = URLSafeTimedSerializer(_segreto, salt="museo-accesso")

app.secret_key = os.environ.get("MUSEO_SECRET_KEY") or _segreto + ":sito-museo"
app.config.update(
    # Nome distinto: i cookie non sono separati per porta, evita conflitti con l'app Accesso
    SESSION_COOKIE_NAME="sito_museo_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Su Render il sito e' in HTTPS: il cookie non deve mai viaggiare in chiaro
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
)


def adesso_utc():
    return datetime.now(timezone.utc)


def local_time(utc_text):
    return datetime.fromisoformat(utc_text).astimezone(ROME).strftime("%d/%m/%Y %H:%M:%S")


# ---------------------------------------------------------------------------
# Login (il token arriva da Accesso)
# ---------------------------------------------------------------------------

def consuma_nonce(nonce):
    """True la prima volta che il nonce viene usato, False dalla seconda (token monouso).

    Salvato nel DB e non in memoria, cosi' vale anche con piu' processi gunicorn.
    """
    if not isinstance(nonce, str) or not nonce:
        return False
    ora = time.time()
    with connect() as db:
        db.execute("DELETE FROM token_usati WHERE scadenza < ?", (ora,))
        try:
            db.execute("INSERT INTO token_usati (nonce, scadenza) VALUES (?, ?)",
                       (nonce, ora + TOKEN_MAX_AGE + 5))
        except sqlite3.IntegrityError:
            return False
    return True


def trova_utente(utente_id, username):
    with connect() as db:
        return db.execute(
            "SELECT ruolo_lavoro FROM utenti WHERE id = ? AND username = ?",
            (utente_id, username),
        ).fetchone()


def login_richiesto(api=False):
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            row = None
            scaduta = time.time() - session.get("login_ts", 0) > DURATA_SESSIONE
            if "utente_id" in session and not scaduta:
                row = trova_utente(session["utente_id"], session.get("utente"))
            if row is None:
                session.clear()
                if api:
                    return jsonify(errore="Non autenticato"), 401
                return redirect(ACCESSO_URL)
            # Il ruolo si legge sempre dal DB: se cambia, vale subito
            g.ruolo = row["ruolo_lavoro"]
            g.puo_sensori = g.ruolo in RUOLI_SENSORI
            return f(*args, **kwargs)
        return wrapper
    return deco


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
    if trova_utente(dati.get("id"), dati.get("username")) is None:
        return redirect(ACCESSO_URL)
    # Cookie di sessione del browser: chiudendo il browser bisogna rifare l'accesso
    session.permanent = False
    session["utente_id"] = dati["id"]
    session["utente"] = dati["username"]
    session["login_ts"] = time.time()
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
        ruolo=g.ruolo,
        puo_sensori=g.puo_sensori,
        ruoli_sensori=sorted(RUOLI_SENSORI),
        accesso_url=ACCESSO_URL,
    ))
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------------------
# Sensori (configurazione salvata nel DB)
# ---------------------------------------------------------------------------

def api_authorized():
    """Richieste dagli ESP32: header X-API-Key uguale a RFID_API_KEY."""
    return bool(API_KEY) and uguali(request.headers.get("X-API-Key", ""), API_KEY)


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
    if now.weekday() not in config["giorni"] or config["da"] == config["a"]:
        return False
    t = now.strftime("%H:%M")
    if config["da"] < config["a"]:
        return config["da"] <= t < config["a"]
    return t >= config["da"] or t < config["a"]  # programma a cavallo della mezzanotte


def orario(text):
    """'9:05' o '09:05' -> '09:05'; None se non e' un orario valido.

    Il formato fisso serve perche' gli orari vengono confrontati come testo.
    """
    try:
        return datetime.strptime(text, "%H:%M").strftime("%H:%M")
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Stato dei lettori: serve a capire quali presenze sono ancora valide
# ---------------------------------------------------------------------------

def aggiorna_lettore(db, lettore, boot_id, adesso, attivo=None):
    """Registra un contatto con il lettore.

    'valido_da' si sposta in avanti quando il lettore si riavvia (boot_id nuovo)
    o passa da spento ad acceso: in entrambi i casi dimentica i biglietti che
    vedeva (senza mandare USCITA) e li ri-segnalera' con una nuova ENTRATA.
    attivo e' passato solo dal poll dello stato (che fa anche da "battito").
    """
    row = db.execute("SELECT * FROM lettori WHERE lettore = ?", (lettore,)).fetchone()
    prima = dict(row) if row else {"boot_id": None, "valido_da": None, "ultimo_poll": None, "attivo": 0}
    riparte = prima["boot_id"] != boot_id or (attivo and not prima["attivo"])
    db.execute(
        "INSERT OR REPLACE INTO lettori (lettore, boot_id, valido_da, ultimo_poll, attivo) "
        "VALUES (?, ?, ?, ?, ?)",
        (lettore, boot_id,
         adesso if riparte else prima["valido_da"],
         adesso if attivo is not None else prima["ultimo_poll"],
         int(attivo) if attivo is not None else prima["attivo"]),
    )


def lettore_online(info, adesso):
    """True/False; None se il lettore non manda il battito (sketch vecchio)."""
    if not info or not info["ultimo_poll"]:
        return None
    return adesso - datetime.fromisoformat(info["ultimo_poll"]) <= LETTORE_OFFLINE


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
            or not isinstance(boot_id, str) or re.fullmatch(BOOT_ID_RE, boot_id) is None
            or not -150 <= rssi <= 10 or not 0 <= time_ms <= 2**32 - 1):
        return jsonify(errore="Dati evento non validi"), 400

    # Sensori spenti: evento scartato, ma risposta 200 cosi' i lettori non ritentano.
    if not sensori_attivi():
        return jsonify(ok=True, nuovo=False, ignorato=True), 200

    now = adesso_utc().isoformat()
    with connect() as db:
        aggiorna_lettore(db, reader, boot_id, now)
        result = db.execute("""
            INSERT OR IGNORE INTO eventi
            (ricevuto_utc, lettore, sala, evento, epc, rssi, tempo_ms, boot_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (now, reader, READER_ROOMS[reader], event, epc, rssi, time_ms, boot_id))
        inserted = result.rowcount == 1
    return jsonify(ok=True, nuovo=inserted), (201 if inserted else 200)


@app.get("/api/sensori/stato")
def stato_sensori_lettori():
    """Usata dagli ESP32 (con chiave API) per sapere se devono leggere o restare spenti.

    Se il lettore manda ?lettore=...&boot_id=... la chiamata vale anche come battito.
    """
    if not api_authorized():
        return jsonify(errore="Chiave API mancante o errata"), 401
    attivo = sensori_attivi()
    lettore = request.args.get("lettore", "")
    boot_id = request.args.get("boot_id", "")
    if lettore in READER_ROOMS and re.fullmatch(BOOT_ID_RE, boot_id):
        with connect() as db:
            aggiorna_lettore(db, lettore, boot_id, adesso_utc().isoformat(), attivo)
    return jsonify(attivo=attivo)


# ---------------------------------------------------------------------------
# API della dashboard - richiedono il login fatto su Accesso
# ---------------------------------------------------------------------------

@app.get("/api/sensori")
@login_richiesto(api=True)
def get_sensori():
    config = load_sensori()
    config["attivo"] = sensori_attivi(config)
    config["puo_modificare"] = g.puo_sensori
    return jsonify(config)


@app.post("/api/sensori")
@login_richiesto(api=True)
def set_sensori():
    if not g.puo_sensori:
        return jsonify(errore="Solo " + " e ".join(sorted(RUOLI_SENSORI))
                       + " possono modificare i sensori."), 403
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
            valore = orario(data[key])
            if valore is None:
                return jsonify(errore="Orario non valido (usa HH:MM)"), 400
            config[key] = valore
    if "giorni" in data:
        days = data["giorni"]
        if (not isinstance(days, list)
                or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6
                           for d in days)):
            return jsonify(errore="Giorni non validi"), 400
        config["giorni"] = sorted(set(days))
    if config["modo"] == "programmato":
        if config["da"] == config["a"]:
            return jsonify(errore="Gli orari di accensione e spegnimento non possono coincidere"), 400
        if not config["giorni"]:
            return jsonify(errore="Scegli almeno un giorno"), 400
    save_sensori(config)
    config["attivo"] = sensori_attivi(config)
    config["puo_modificare"] = g.puo_sensori
    return jsonify(config)


@app.get("/api/dati")
@login_richiesto(api=True)
def api_dati():
    """Tutto cio' che serve alla dashboard in una sola chiamata JSON."""
    now = adesso_utc()
    inizio_oggi = (datetime.now(ROME).replace(hour=0, minute=0, second=0, microsecond=0)
                   .astimezone(timezone.utc).isoformat())
    sensori_on = sensori_attivi()
    with connect() as db:
        recenti = [dict(r) for r in db.execute(
            "SELECT id, ricevuto_utc, sala, evento, epc, rssi FROM eventi "
            "ORDER BY id DESC LIMIT 100").fetchall()]
        totale = db.execute("SELECT COUNT(*) FROM eventi").fetchone()[0]
        oggi = db.execute("SELECT COUNT(*) FROM eventi WHERE ricevuto_utc >= ?",
                          (inizio_oggi,)).fetchone()[0]
        serie_raw = db.execute("SELECT ricevuto_utc FROM eventi WHERE ricevuto_utc >= ?",
                               ((now - timedelta(minutes=30)).isoformat(),)).fetchall()
        lettori = {r["lettore"]: dict(r) for r in db.execute("SELECT * FROM lettori")}
        # Ultimo evento di oggi per ogni coppia (biglietto, lettore)
        ultimi = [dict(r) for r in db.execute("""
            SELECT e.id, e.ricevuto_utc, e.lettore, e.sala, e.evento, e.epc, e.boot_id
            FROM eventi e
            JOIN (SELECT MAX(id) AS id FROM eventi WHERE ricevuto_utc >= ?
                  GROUP BY epc, lettore) u ON u.id = e.id
            ORDER BY e.id DESC
        """, (inizio_oggi,)).fetchall()]

    serie = [0] * 30  # ultimi 30 minuti, l'ultimo elemento e' il minuto corrente
    for row in serie_raw:
        eta = int((now - datetime.fromisoformat(row[0])).total_seconds() // 60)
        if 0 <= eta < 30:
            serie[29 - eta] += 1

    online = {nome: lettore_online(lettori.get(nome), now) for nome in READER_ROOMS}

    def presente(ev):
        """Un'ENTRATA vale solo se il lettore e' ancora acceso e non l'ha dimenticata."""
        info = lettori.get(ev["lettore"])
        if not sensori_on or ev["evento"] != "ENTRATA_NEL_RAGGIO" or info is None:
            return False
        if info["boot_id"] != ev["boot_id"]:
            return False
        if info["ultimo_poll"] and not info["attivo"]:
            return False  # l'ultima volta il lettore era spento: ha gia' dimenticato tutti
        if info["valido_da"] and ev["ricevuto_utc"] < info["valido_da"]:
            return False
        return online[ev["lettore"]] is not False

    # Per ogni biglietto: la sala dove e' rilevato ora (l'ENTRATA valida piu' recente),
    # altrimenti l'ultima sala in cui e' stato visto.
    biglietti = {}
    for ev in ultimi:
        valido = presente(ev)
        attuale = biglietti.get(ev["epc"])
        if attuale is None:
            biglietti[ev["epc"]] = dict(ev, presente=valido, visto_utc=ev["ricevuto_utc"])
        elif valido and not attuale["presente"]:
            biglietti[ev["epc"]] = dict(ev, presente=True, visto_utc=attuale["visto_utc"])

    sale = {nome: {"presenti": 0, "epc": [], "lettore_online": online[lettore]}
            for lettore, nome in READER_ROOMS.items()}
    visitatori = []
    for b in biglietti.values():
        visitatori.append({"epc": b["epc"], "sala": b["sala"], "presente": b["presente"],
                           "visto_utc": b["visto_utc"], "ora": local_time(b["visto_utc"])})
        if b["presente"] and b["sala"] in sale:
            sale[b["sala"]]["presenti"] += 1
            sale[b["sala"]]["epc"].append({"epc": b["epc"], "ts": b["ricevuto_utc"]})
    visitatori.sort(key=lambda v: v["visto_utc"], reverse=True)

    for item in recenti:
        item["ora"] = local_time(item["ricevuto_utc"])
    return jsonify(ora_server=now.isoformat(), totale=totale, oggi=oggi, sensori_attivi=sensori_on,
                   serie=serie, sale=sale, visti_oggi=len(visitatori),
                   visitatori=visitatori[:500], eventi=recenti)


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
    host, debug = opzione_debug()
    app.run(host=host, port=int(os.environ.get("PORT", 5002)), debug=debug)

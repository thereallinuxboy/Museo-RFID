import os
import re
import sqlite3
from datetime import datetime, timezone
import secrets
from flask import Flask, jsonify, render_template, request, session
from itsdangerous import URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("ACCESSO_SECRET_KEY", "chiave-accesso-museo-dev")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.abspath(os.path.join(BASE_DIR, "..", "Server", "museo.db"))
DATABASE = os.environ.get("MUSEO_DB_FILE", DEFAULT_DB)
SITO_MUSEO_URL = os.environ.get("SITO_MUSEO_URL", "http://127.0.0.1:5002")
SECRET_FILE = os.path.join(os.path.dirname(os.path.abspath(DATABASE)), ".museo_secret")


def segreto_condiviso():
    """Segreto condiviso con SitoMuseo per firmare i token di accesso.

    Usa MUSEO_SHARED_SECRET se impostato, altrimenti un file generato una volta
    accanto al database (letto anche da SitoMuseo).
    """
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


firmatore = URLSafeTimedSerializer(segreto_condiviso(), salt="museo-accesso")


def url_ingresso_sito(utente_id, username, ruolo):
    token = firmatore.dumps({
        "id": utente_id,
        "username": username,
        "ruolo": ruolo,
        "nonce": secrets.token_urlsafe(16),
    })
    return SITO_MUSEO_URL.rstrip("/") + "/entra?token=" + token


def connect():
    os.makedirs(os.path.dirname(os.path.abspath(DATABASE)), exist_ok=True)
    conn = sqlite3.connect(DATABASE, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_users_db():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS utenti (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                ruolo_lavoro TEXT NOT NULL,
                domanda_sicurezza TEXT NOT NULL DEFAULT '',
                risposta_hash TEXT NOT NULL DEFAULT '',
                creato_utc TEXT NOT NULL
            )
        """)
        # Aggiorna automaticamente il DB se esisteva già senza le colonne di sicurezza
        colonne = [r["name"] for r in db.execute("PRAGMA table_info(utenti)").fetchall()]
        if "domanda_sicurezza" not in colonne:
            db.execute("ALTER TABLE utenti ADD COLUMN domanda_sicurezza TEXT NOT NULL DEFAULT ''")
        if "risposta_hash" not in colonne:
            db.execute("ALTER TABLE utenti ADD COLUMN risposta_hash TEXT NOT NULL DEFAULT ''")


init_users_db()


@app.get("/")
def pagina_accesso():
    session.clear()
    return render_template("accesso.html", sito_museo_url=SITO_MUSEO_URL)


@app.post("/api/registrati")
def api_registrati():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    ruolo_lavoro = (data.get("ruolo_lavoro") or "").strip()
    domanda = (data.get("domanda_sicurezza") or "").strip()
    risposta = (data.get("risposta_sicurezza") or "").strip().lower()

    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        return jsonify(errore="Username non valido (3-32 caratteri: lettere, numeri, _, ., -)"), 400
    if len(password) < 6:
        return jsonify(errore="La password deve avere almeno 6 caratteri"), 400
    if not ruolo_lavoro:
        return jsonify(errore="Seleziona o inserisci un ruolo di lavoro"), 400
    if not domanda or not risposta:
        return jsonify(errore="Scegli una domanda di sicurezza e inserisci la risposta"), 400

    pw_hash = generate_password_hash(password)
    risposta_hash = generate_password_hash(risposta)
    now_utc = datetime.now(timezone.utc).isoformat()

    try:
        with connect() as db:
            esistente = db.execute(
                "SELECT id FROM utenti WHERE username = ?", (username,)
            ).fetchone()
            if esistente is not None:
                return jsonify(errore="Username gia' esistente. Scegline un altro."), 409

            cur = db.execute(
                """INSERT INTO utenti 
                   (username, password_hash, ruolo_lavoro, domanda_sicurezza, risposta_hash, creato_utc) 
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (username, pw_hash, ruolo_lavoro, domanda, risposta_hash, now_utc),
            )
            utente_id = cur.lastrowid
    except sqlite3.IntegrityError:
        return jsonify(errore="Username gia' esistente. Scegline un altro."), 409

    return jsonify(
        ok=True,
        utente={"id": utente_id, "username": username, "ruolo_lavoro": ruolo_lavoro},
        redirect_url=url_ingresso_sito(utente_id, username, ruolo_lavoro),
    ), 201


@app.post("/api/accedi")
def api_accedi():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    if not username or not password:
        return jsonify(errore="Inserisci username e password"), 400

    with connect() as db:
        row = db.execute(
            "SELECT id, username, password_hash, ruolo_lavoro FROM utenti WHERE username = ?",
            (username,),
        ).fetchone()

    if row is None or not check_password_hash(row["password_hash"], password):
        return jsonify(errore="Credenziali non valide"), 401

    return jsonify(
        ok=True,
        utente={"id": row["id"], "username": row["username"], "ruolo_lavoro": row["ruolo_lavoro"]},
        redirect_url=url_ingresso_sito(row["id"], row["username"], row["ruolo_lavoro"]),
    )


@app.post("/api/recupera")
def api_recupera():
    data = request.get_json(silent=True) or {}
    ruolo_lavoro = (data.get("ruolo_lavoro") or "").strip()
    domanda = (data.get("domanda_sicurezza") or "").strip()
    risposta = (data.get("risposta_sicurezza") or "").strip().lower()
    nuova_password = data.get("nuova_password") or ""

    if not ruolo_lavoro or not domanda or not risposta:
        return jsonify(errore="Compila ruolo, domanda e risposta di sicurezza"), 400
    if len(nuova_password) < 6:
        return jsonify(errore="La nuova password deve avere almeno 6 caratteri"), 400

    with connect() as db:
        candidati = db.execute(
            "SELECT id, username, risposta_hash FROM utenti WHERE ruolo_lavoro = ? AND domanda_sicurezza = ?",
            (ruolo_lavoro, domanda),
        ).fetchall()

        utente_trovato = None
        for row in candidati:
            if row["risposta_hash"] and check_password_hash(row["risposta_hash"], risposta):
                utente_trovato = row
                break

        if utente_trovato is None:
            return jsonify(errore="Nessun account corrisponde ai dati inseriti"), 401

        nuovo_hash = generate_password_hash(nuova_password)
        db.execute(
            "UPDATE utenti SET password_hash = ? WHERE id = ?",
            (nuovo_hash, utente_trovato["id"]),
        )

    return jsonify(
        ok=True,
        username=utente_trovato["username"],
        messaggio=f"Password aggiornata! Il tuo username è: {utente_trovato['username']}",
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    app.run(host="0.0.0.0", port=port, debug=True)
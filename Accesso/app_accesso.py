"""Accesso: login, registrazione (con codice di invito) e recupero password degli operatori.

Dopo il login rimanda al SitoMuseo con un token firmato, monouso e valido 60 secondi.
"""
import os
import re
import secrets
import sqlite3
import sys
import time
from datetime import datetime, timezone

from flask import Flask, jsonify, render_template, request
from itsdangerous import URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

# Permette di importare condiviso.py anche avviando questo file da solo
RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if RADICE not in sys.path:
    sys.path.insert(0, RADICE)
from condiviso import DOMANDE, RUOLI, connect, init_db, opzione_debug, segreto_condiviso, uguali  # noqa: E402

app = Flask(__name__)

SITO_MUSEO_URL = os.environ.get("SITO_MUSEO_URL", "http://127.0.0.1:5002")
# Senza codice di invito la registrazione e' disattivata: nessuno puo' crearsi un account da solo.
CODICE_INVITO = os.environ.get("MUSEO_CODICE_INVITO", "")

# azione -> (tentativi falliti ammessi, finestra in secondi)
LIMITI = {
    "accedi": (10, 15 * 60),      # per username
    "registrati": (10, 15 * 60),  # per indirizzo IP (codice di invito sbagliato)
    "recupera": (5, 60 * 60),     # per username
}

init_db()
firmatore = URLSafeTimedSerializer(segreto_condiviso(), salt="museo-accesso")
# Usato quando lo username non esiste, cosi' la risposta impiega lo stesso tempo
HASH_FINTO = generate_password_hash(secrets.token_hex(8))


def url_ingresso_sito(utente_id, username):
    token = firmatore.dumps({
        "id": utente_id,
        "username": username,
        "nonce": secrets.token_urlsafe(16),
    })
    return SITO_MUSEO_URL.rstrip("/") + "/entra?token=" + token


# ---------------------------------------------------------------------------
# Limite ai tentativi falliti (salvato nel DB, vale per tutti i processi)
# ---------------------------------------------------------------------------

def troppi_tentativi(azione, chiave):
    massimo, finestra = LIMITI[azione]
    ora = time.time()
    with connect() as db:
        db.execute("DELETE FROM tentativi WHERE ts < ?", (ora - 24 * 3600,))
        n = db.execute("SELECT COUNT(*) FROM tentativi WHERE chiave = ? AND ts >= ?",
                       (f"{azione}:{chiave}", ora - finestra)).fetchone()[0]
    return n >= massimo


def registra_fallimento(azione, chiave):
    with connect() as db:
        db.execute("INSERT INTO tentativi (chiave, ts) VALUES (?, ?)",
                   (f"{azione}:{chiave}", time.time()))


def azzera_tentativi(azione, chiave):
    with connect() as db:
        db.execute("DELETE FROM tentativi WHERE chiave = ?", (f"{azione}:{chiave}",))


def risposta_troppi_tentativi():
    return jsonify(errore="Troppi tentativi falliti. Riprova tra qualche minuto."), 429


def testo(data, campo):
    valore = data.get(campo)
    return valore.strip() if isinstance(valore, str) else ""


# ---------------------------------------------------------------------------
# Pagine e API
# ---------------------------------------------------------------------------

@app.get("/")
def pagina_accesso():
    return render_template(
        "accesso.html",
        sito_museo_url=SITO_MUSEO_URL,
        ruoli=RUOLI,
        domande=DOMANDE,
        registrazione_attiva=bool(CODICE_INVITO),
    )


@app.post("/api/registrati")
def api_registrati():
    if not CODICE_INVITO:
        return jsonify(errore="La registrazione e' disattivata. Chiedi un account al responsabile."), 403
    ip = request.remote_addr or "?"
    if troppi_tentativi("registrati", ip):
        return risposta_troppi_tentativi()

    data = request.get_json(silent=True) or {}
    username = testo(data, "username")
    password = data.get("password") if isinstance(data.get("password"), str) else ""
    ruolo_lavoro = testo(data, "ruolo_lavoro")
    domanda = testo(data, "domanda_sicurezza")
    risposta = testo(data, "risposta_sicurezza").lower()
    codice = testo(data, "codice_invito")

    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        return jsonify(errore="Username non valido (3-32 caratteri: lettere, numeri, _, ., -)"), 400
    if len(password) < 6:
        return jsonify(errore="La password deve avere almeno 6 caratteri"), 400
    if ruolo_lavoro not in RUOLI:
        return jsonify(errore="Seleziona un ruolo di lavoro dall'elenco"), 400
    if domanda not in DOMANDE or not risposta:
        return jsonify(errore="Scegli una domanda di sicurezza e inserisci la risposta"), 400
    if not uguali(codice, CODICE_INVITO):
        registra_fallimento("registrati", ip)
        return jsonify(errore="Codice di invito non valido"), 403

    try:
        with connect() as db:
            cur = db.execute(
                """INSERT INTO utenti
                   (username, password_hash, ruolo_lavoro, domanda_sicurezza, risposta_hash, creato_utc)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (username, generate_password_hash(password), ruolo_lavoro, domanda,
                 generate_password_hash(risposta), datetime.now(timezone.utc).isoformat()),
            )
            utente_id = cur.lastrowid
    except sqlite3.IntegrityError:
        return jsonify(errore="Username gia' esistente. Scegline un altro."), 409

    return jsonify(
        ok=True,
        utente={"id": utente_id, "username": username, "ruolo_lavoro": ruolo_lavoro},
        redirect_url=url_ingresso_sito(utente_id, username),
    ), 201


@app.post("/api/accedi")
def api_accedi():
    data = request.get_json(silent=True) or {}
    username = testo(data, "username")
    password = data.get("password") if isinstance(data.get("password"), str) else ""

    if not username or not password:
        return jsonify(errore="Inserisci username e password"), 400
    chiave = username.lower()
    if troppi_tentativi("accedi", chiave):
        return risposta_troppi_tentativi()

    with connect() as db:
        row = db.execute(
            "SELECT id, username, password_hash, ruolo_lavoro FROM utenti WHERE username = ?",
            (username,),
        ).fetchone()

    hash_salvato = row["password_hash"] if row else HASH_FINTO
    if not check_password_hash(hash_salvato, password) or row is None:
        registra_fallimento("accedi", chiave)
        return jsonify(errore="Credenziali non valide"), 401

    azzera_tentativi("accedi", chiave)
    return jsonify(
        ok=True,
        utente={"id": row["id"], "username": row["username"], "ruolo_lavoro": row["ruolo_lavoro"]},
        redirect_url=url_ingresso_sito(row["id"], row["username"]),
    )


@app.post("/api/recupera")
def api_recupera():
    """Nuova password con username + domanda e risposta di sicurezza."""
    data = request.get_json(silent=True) or {}
    username = testo(data, "username")
    domanda = testo(data, "domanda_sicurezza")
    risposta = testo(data, "risposta_sicurezza").lower()
    nuova_password = data.get("nuova_password") if isinstance(data.get("nuova_password"), str) else ""

    if not username or domanda not in DOMANDE or not risposta:
        return jsonify(errore="Compila username, domanda e risposta di sicurezza"), 400
    if len(nuova_password) < 6:
        return jsonify(errore="La nuova password deve avere almeno 6 caratteri"), 400
    chiave = username.lower()
    if troppi_tentativi("recupera", chiave):
        return risposta_troppi_tentativi()

    with connect() as db:
        row = db.execute(
            "SELECT id, username, domanda_sicurezza, risposta_hash FROM utenti WHERE username = ?",
            (username,),
        ).fetchone()
        hash_salvato = row["risposta_hash"] if row and row["risposta_hash"] else HASH_FINTO
        risposta_ok = check_password_hash(hash_salvato, risposta)
        if row is None or not row["risposta_hash"] or row["domanda_sicurezza"] != domanda or not risposta_ok:
            ok = False
        else:
            ok = True
            db.execute("UPDATE utenti SET password_hash = ? WHERE id = ?",
                       (generate_password_hash(nuova_password), row["id"]))

    if not ok:
        registra_fallimento("recupera", chiave)
        return jsonify(errore="I dati inseriti non sono corretti"), 401

    azzera_tentativi("recupera", chiave)
    azzera_tentativi("accedi", chiave)
    return jsonify(ok=True, username=row["username"],
                   messaggio="Password aggiornata: ora puoi accedere.")


if __name__ == "__main__":
    host, debug = opzione_debug()
    app.run(host=host, port=int(os.environ.get("PORT", 5001)), debug=debug)

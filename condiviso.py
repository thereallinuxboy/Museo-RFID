"""Codice condiviso tra Accesso e SitoMuseo: database, segreto per i token, ruoli.

Le due app usano lo stesso database SQLite; qui c'e' l'unica definizione delle
tabelle, cosi' non possono andare fuori sincrono.
"""
import os
import secrets
import sqlite3
from contextlib import contextmanager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.abspath(
    os.environ.get("MUSEO_DB_FILE", os.path.join(BASE_DIR, "Server", "museo.db")))
SECRET_FILE = os.path.join(os.path.dirname(DATABASE), ".museo_secret")

RUOLI = [
    "Curatore",
    "Conservatore",
    "Guida museale",
    "Biglietteria",
    "Tecnico sensori",
    "Operatore di sala",
]
# Solo questi ruoli possono accendere/spegnere i sensori o cambiarne il programma.
RUOLI_SENSORI = {"Curatore", "Tecnico sensori"}

DOMANDE = {
    "animale": "Nome del tuo primo animale domestico?",
    "citta": "Città di nascita di tua madre?",
    "scuola": "Nome della tua scuola elementare?",
    "opera": "La tua opera d'arte preferita?",
}


@contextmanager
def connect():
    """Apre il DB, fa commit (o rollback in caso di errore) e lo chiude sempre."""
    conn = sqlite3.connect(DATABASE, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    os.makedirs(os.path.dirname(DATABASE), exist_ok=True)
    with connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS utenti (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                ruolo_lavoro TEXT NOT NULL,
                domanda_sicurezza TEXT NOT NULL DEFAULT '',
                risposta_hash TEXT NOT NULL DEFAULT '',
                creato_utc TEXT NOT NULL
            );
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
            );
            CREATE INDEX IF NOT EXISTS idx_eventi_ricevuto ON eventi(ricevuto_utc);
            CREATE TABLE IF NOT EXISTS impostazioni (
                chiave TEXT PRIMARY KEY,
                valore TEXT NOT NULL
            );
            -- Stato di ogni lettore ESP32, serve a capire quali presenze sono ancora valide
            CREATE TABLE IF NOT EXISTS lettori (
                lettore TEXT PRIMARY KEY,
                boot_id TEXT,
                valido_da TEXT,
                ultimo_poll TEXT,
                attivo INTEGER NOT NULL DEFAULT 0
            );
            -- Token di ingresso gia' usati (monouso), condivisi tra tutti i processi
            CREATE TABLE IF NOT EXISTS token_usati (
                nonce TEXT PRIMARY KEY,
                scadenza REAL NOT NULL
            );
            -- Tentativi falliti di login/registrazione/recupero (limite anti forza bruta)
            CREATE TABLE IF NOT EXISTS tentativi (
                chiave TEXT NOT NULL,
                ts REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tentativi ON tentativi(chiave, ts);
        """)
        # Aggiorna automaticamente un DB creato prima delle domande di sicurezza
        colonne = [r["name"] for r in db.execute("PRAGMA table_info(utenti)").fetchall()]
        if "domanda_sicurezza" not in colonne:
            db.execute("ALTER TABLE utenti ADD COLUMN domanda_sicurezza TEXT NOT NULL DEFAULT ''")
        if "risposta_hash" not in colonne:
            db.execute("ALTER TABLE utenti ADD COLUMN risposta_hash TEXT NOT NULL DEFAULT ''")


def segreto_condiviso():
    """Segreto per firmare i token di ingresso tra Accesso e SitoMuseo.

    Usa MUSEO_SHARED_SECRET se impostato, altrimenti un file generato una volta
    accanto al database.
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


def uguali(a, b):
    """Confronto a tempo costante che non va in errore con caratteri non ASCII."""
    return secrets.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))


def opzione_debug():
    """Host e debug per l'avvio diretto con python (mai il debugger esposto in rete)."""
    debug = os.environ.get("MUSEO_DEBUG") == "1"
    host = os.environ.get("HOST", "127.0.0.1")
    if debug and host not in ("127.0.0.1", "localhost", "::1"):
        # Il debugger di Werkzeug permette di eseguire codice: solo in locale.
        print("MUSEO_DEBUG ignorato: il debugger si attiva solo con HOST=127.0.0.1")
        debug = False
    return host, debug

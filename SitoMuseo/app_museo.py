import os
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from flask import Flask, jsonify, render_template, request

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.abspath(os.path.join(BASE_DIR, "..", "Server", "museo.db"))
DATABASE = os.environ.get("MUSEO_DB_FILE", DEFAULT_DB)
ACCESSO_URL = os.environ.get("ACCESSO_URL", "http://127.0.0.1:5001")

READER_ROOMS = {
    "ESP32_SALA_A": "Sala A",
    "ESP32_SALA_B": "Sala B",
    "ESP32_SALA_C": "Sala C",
}
ROME = ZoneInfo("Europe/Rome")


def connect():
    conn = sqlite3.connect(DATABASE, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def local_time(utc_text):
    return datetime.fromisoformat(utc_text).astimezone(ROME).strftime("%d/%m/%Y %H:%M:%S")


@app.get("/")
def sito_museo():
    utente = (request.args.get("utente") or "").strip()
    ruolo = (request.args.get("ruolo") or "").strip()
    return render_template(
        "dashboard.html",
        utente=utente,
        ruolo=ruolo,
        accesso_url=ACCESSO_URL,
    )


@app.get("/api/dati")
def api_dati():
    now = datetime.now(timezone.utc)
    inizio_oggi = datetime.now(ROME).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        with connect() as db:
            recent = [dict(r) for r in db.execute(
                "SELECT id, ricevuto_utc, sala, evento, epc, rssi FROM eventi "
                "ORDER BY id DESC LIMIT 300"
            ).fetchall()]
            totale = db.execute("SELECT COUNT(*) FROM eventi").fetchone()[0]
            oggi = db.execute(
                "SELECT COUNT(*) FROM eventi WHERE ricevuto_utc >= ?",
                (inizio_oggi.astimezone(timezone.utc).isoformat(),),
            ).fetchone()[0]
            serie_raw = db.execute(
                "SELECT ricevuto_utc FROM eventi WHERE ricevuto_utc >= ?",
                ((now - timedelta(minutes=30)).isoformat(),),
            ).fetchall()
    except sqlite3.OperationalError:
        recent, totale, oggi, serie_raw = [], 0, 0, []

    serie = [0] * 30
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
                sale[item["sala"]]["epc"].append({"epc": item["epc"], "ts": item["ricevuto_utc"]})

    return jsonify(
        ora_server=now.isoformat(),
        totale=totale,
        oggi=oggi,
        serie=serie,
        sale=sale,
        visitatori=visitatori,
        eventi=recent[:100],
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5002))
    app.run(host="0.0.0.0", port=port, debug=True)
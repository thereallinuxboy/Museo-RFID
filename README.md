# Museo RFID

Sistema di monitoraggio dei visitatori di un museo tramite biglietti RFID UHF.
Ogni sala ha un lettore (ESP32 + modulo FM-506, simulato su Wokwi) che invia gli
eventi di ENTRATA/USCITA a un server Flask con dashboard per gli operatori.

## Struttura

| Cartella / file | Contenuto |
|---|---|
| `Accesso/` | Login e registrazione degli operatori (Flask) |
| `SitoMuseo/` | Dashboard e API per i lettori RFID (Flask) |
| `wokwi/` | Sketch ESP32 per le sale A, B, C e simulatore del chip FM-506 |
| `Server/` | Database SQLite (creato in automatico, non incluso nel repo) |
| `wsgi.py` | Avvia i due siti in un unico servizio (`/` e `/accesso/`) |

## Avvio in locale

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export RFID_API_KEY="una-chiave-a-scelta"
python wsgi.py
```

Il sito è su http://127.0.0.1:5000 (login su `/accesso/`).

## Deploy su Render

- **Build command:** `pip install -r requirements.txt`
- **Start command:** `gunicorn wsgi:application`
- **Variabili d'ambiente:** vedi [.env.example](.env.example) (almeno `RFID_API_KEY` e `MUSEO_SHARED_SECRET`)

## Sketch Wokwi

Negli sketch dentro `wokwi/` imposta:

- `SERVER_BASE`: indirizzo del server (es. `https://museo-rfid.onrender.com`)
- `API_KEY`: lo stesso valore di `RFID_API_KEY` sul server
- `DEVICE_ID`: `ESP32_SALA_A`, `ESP32_SALA_B` o `ESP32_SALA_C`

Finché `API_KEY` vale `INSERISCI_API_KEY` lo sketch non invia nulla.

## API

| Endpoint | Uso | Protezione |
|---|---|---|
| `POST /api/eventi` | Eventi dai lettori | Header `X-API-Key` |
| `GET /api/sensori/stato` | I lettori chiedono se devono restare attivi | Header `X-API-Key` |
| `GET /health` | Controllo che il servizio sia attivo | Nessuna |
| `/`, `/api/dati`, `/api/sensori`, `/api/export.csv` | Dashboard | Login operatore |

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
| `condiviso.py` | Database, ruoli e segreto usati da entrambe le app |
| `wsgi.py` | Avvia i due siti in un unico servizio (`/` e `/accesso/`) |

## Avvio in locale

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export RFID_API_KEY="una-chiave-a-scelta"
export MUSEO_CODICE_INVITO="un-codice-a-scelta"
python wsgi.py
```

Il sito è su http://127.0.0.1:5000 (login su `/accesso/`). Per il debugger di Flask aggiungi `export MUSEO_DEBUG=1`.

## Account e permessi

- Per **registrarsi** serve il codice di invito (`MUSEO_CODICE_INVITO`). Se la variabile è vuota la registrazione è disattivata.
- Solo i ruoli **Curatore** e **Tecnico sensori** possono accendere/spegnere i sensori o cambiarne il programma; gli altri li vedono e basta.
- **Password dimenticata:** si reimposta con username + domanda e risposta di sicurezza (massimo 5 tentativi all'ora).
- Dopo 10 password sbagliate lo username resta bloccato per 15 minuti.
- La sessione finisce chiudendo il browser o dopo 8 ore.

## Deploy su Render

- **Build command:** `pip install -r requirements.txt`
- **Start command:** `gunicorn wsgi:application`
- **Variabili d'ambiente:** vedi [.env.example](.env.example) (almeno `RFID_API_KEY`, `MUSEO_SHARED_SECRET` e `MUSEO_CODICE_INVITO`)

## Sketch Wokwi

Negli sketch dentro `wokwi/` imposta:

- `SERVER_BASE`: indirizzo del server (es. `https://museo-rfid.onrender.com`)
- `API_KEY`: lo stesso valore di `RFID_API_KEY` sul server
- `DEVICE_ID`: `ESP32_SALA_A`, `ESP32_SALA_B` o `ESP32_SALA_C`

Finché `API_KEY` vale `INSERISCI_API_KEY` lo sketch non invia nulla.

Ogni 15 s il lettore chiede lo stato dei sensori mandando anche `lettore` e `boot_id`: per il server è il "battito" del lettore.
Un biglietto conta come presente solo se la sua ultima ENTRATA è di oggi e il lettore di quella sala è ancora acceso,
non si è riavviato e non è passato per lo stato spento. Se un lettore tace da 60 s la dashboard lo segnala come non raggiungibile.

## API

| Endpoint | Uso | Protezione |
|---|---|---|
| `POST /api/eventi` | Eventi dai lettori | Header `X-API-Key` |
| `GET /api/sensori/stato?lettore=…&boot_id=…` | I lettori chiedono se devono restare attivi (vale come battito) | Header `X-API-Key` |
| `GET /health` | Controllo che il servizio sia attivo | Nessuna |
| `/`, `/api/dati`, `/api/sensori`, `/api/export.csv` | Dashboard | Login operatore |

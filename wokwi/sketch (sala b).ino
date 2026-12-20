// Museo RFID - lettore di sala (ESP32 + simulatore FM-506 su Wokwi)
//
// Legge i biglietti dal lettore UHF via UART, rileva ENTRATA/USCITA dal raggio
// e invia gli eventi al server (SitoMuseo/app_museo.py) con la chiave API.
// Ogni sala usa una copia di questo sketch: cambia solo DEVICE_ID.

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClient.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>

// ---------------------------------------------------------------------------
// Configurazione
// ---------------------------------------------------------------------------
const char *SERVER_BASE = "https://museo-rfid.onrender.com";
// Deve essere uguale a RFID_API_KEY sul server.
// ATTENZIONE: se il progetto Wokwi e' pubblico, la chiave e' visibile a tutti.
const char *API_KEY = "INSERISCI_API_KEY";

const char *WIFI_SSID = "Wokwi-GUEST";
const char *WIFI_PASSWORD = "";

// ESP32_SALA_A, ESP32_SALA_B oppure ESP32_SALA_C
const char *DEVICE_ID = "ESP32_SALA_B";

constexpr int PIN_RFID_RX = 16;
constexpr int PIN_RFID_TX = 17;
constexpr int PIN_RFID_EN = 4;     // abilita il lettore (HIGH = acceso)
constexpr int PIN_LED = 2;         // lampeggia a ogni evento
constexpr int PIN_LED_STATO = 5;   // acceso = sensori attivi

constexpr uint32_t TIMEOUT_ASSENZA_MS = 4000;  // senza letture per 4 s -> uscita
constexpr uint8_t LETTURE_CONFERMA = 2;        // letture consecutive per confermare l'entrata
constexpr uint32_t POLL_STATO_MS = 15000;      // ogni quanto chiedere lo stato dei sensori
constexpr uint32_t INVIO_MIN_MS = 600;         // pausa minima tra due invii
constexpr uint32_t INVIO_MAX_MS = 30000;       // pausa massima dopo errori ripetuti
constexpr uint32_t WIFI_RETRY_MS = 7000;
constexpr uint16_t HTTP_TIMEOUT_MS = 20000;    // Render gratuito puo' metterci molto a "svegliarsi"
constexpr uint8_t MAX_PENDING = 16;
constexpr size_t MAX_LINEA = 95;

// ---------------------------------------------------------------------------
// Stato
// ---------------------------------------------------------------------------
HardwareSerial rfid(2);
WiFiClientSecure tlsClient;
WiFiClient plainClient;

String lineBuffer;
String bootId;
bool sensorsOn = false;
bool statoDaChiedere = true;     // chiede subito lo stato appena c'e' il Wi-Fi
bool wifiEraConnesso = false;
uint32_t ledUntil = 0;
uint32_t lastSendAttempt = 0;
uint32_t sendDelay = INVIO_MIN_MS;
uint32_t lastWifiRetry = 0;
uint32_t lastStatePoll = 0;

// I biglietti di prova: devono coincidere con epc_table[] in fm506-sim.chip.c
struct Visitor {
  const char *epc;
  uint32_t lastSeen;
  int lastRssi;
  uint8_t hits;
  bool detected;
};
Visitor visitors[] = {
  {"E2000017221101441890A001", 0, 0, 0, false},
  {"E2000017221101441890A002", 0, 0, 0, false},
  {"E2000017221101441890A003", 0, 0, 0, false},
};

// Coda circolare degli eventi da inviare (resiste a Wi-Fi o server assenti)
struct PendingEvent {
  const char *eventType;
  const char *epc;
  int rssi;
  uint32_t eventMs;
};
PendingEvent pending[MAX_PENDING];
uint8_t head = 0;
uint8_t pendingCount = 0;

// ---------------------------------------------------------------------------
// HTTP
// ---------------------------------------------------------------------------
String url(const char *path) { return String(SERVER_BASE) + path; }

bool configOk() {
  static bool avvisato = false;
  const bool ok = strlen(API_KEY) > 0 && strstr(API_KEY, "INSERISCI") == nullptr &&
                  strstr(SERVER_BASE, "INSERISCI") == nullptr;
  if (!ok && !avvisato) {
    avvisato = true;
    Serial.println("Configura SERVER_BASE e API_KEY in sketch.ino prima di inviare");
  }
  return ok;
}

bool beginRequest(HTTPClient &http, const String &target) {
  tlsClient.stop();
  bool started;
  if (target.startsWith("https://")) {
    // Demo: nessuna verifica del certificato (su Wokwi non c'e' un archivio CA comodo)
    tlsClient.setInsecure();
    tlsClient.setTimeout(HTTP_TIMEOUT_MS / 1000);
    started = http.begin(tlsClient, target);
  } else {
    started = http.begin(plainClient, target);
  }
  if (started) {
    http.setReuse(false);
    http.setTimeout(HTTP_TIMEOUT_MS);
    http.addHeader("X-API-Key", API_KEY);
    http.addHeader("Connection", "close");
  }
  return started;
}

void endRequest(HTTPClient &http) {
  http.end();
  tlsClient.stop();
}

void printNetError(const char *ctx, int status, const String &body) {
  char sslErr[128] = {0};
  tlsClient.lastError(sslErr, sizeof(sslErr));
  Serial.printf("%s fallito -> HTTP %d (%s) %s| SSL: %s\n", ctx, status,
                status > 0 ? "" : HTTPClient::errorToString(status).c_str(),
                body.c_str(), sslErr);
}

// Legge un booleano da un JSON semplice, es. {"attivo": true}
bool jsonBool(const String &body, const char *key, bool &out) {
  const String needle = String("\"") + key + "\"";
  int k = body.indexOf(needle);
  if (k < 0) return false;
  int colon = body.indexOf(':', k + needle.length());
  if (colon < 0) return false;
  String value = body.substring(colon + 1);
  value.trim();
  if (value.startsWith("true")) { out = true; return true; }
  if (value.startsWith("false")) { out = false; return true; }
  return false;
}

// ---------------------------------------------------------------------------
// Sensori
// ---------------------------------------------------------------------------
void setSensors(bool on) {
  if (on == sensorsOn) return;
  sensorsOn = on;
  digitalWrite(PIN_RFID_EN, on ? HIGH : LOW);
  digitalWrite(PIN_LED_STATO, on ? HIGH : LOW);
  lineBuffer = "";
  for (Visitor &v : visitors) {
    v.hits = 0;
    v.detected = false;
    v.lastSeen = 0;
  }
  Serial.println(on ? "SENSORI ACCESI: lettore abilitato"
                    : "SENSORI SPENTI: lettore disabilitato");
}

void pollSensorState() {
  HTTPClient http;
  // lettore e boot_id fanno da "battito": il server capisce se il lettore e' acceso
  if (!beginRequest(http, url("/api/sensori/stato") + "?lettore=" + DEVICE_ID + "&boot_id=" + bootId)) return;
  const int status = http.GET();
  const String body = (status > 0) ? http.getString() : "";
  endRequest(http);
  if (status != 200) {
    printNetError("Stato sensori", status, body);
    return;
  }
  bool attivo;
  if (jsonBool(body, "attivo", attivo)) setSensors(attivo);
}

// ---------------------------------------------------------------------------
// Eventi
// ---------------------------------------------------------------------------
void reportEvent(const char *type, const char *epc, int rssi) {
  const uint32_t now = millis();
  Serial.printf("EVENTO %s | EPC=%s | RSSI=%d | ms=%lu\n", type, epc, rssi, (unsigned long)now);
  digitalWrite(PIN_LED, HIGH);
  ledUntil = now + 130;
  if (pendingCount >= MAX_PENDING) {
    Serial.println("CODA PIENA: evento scartato");
    return;
  }
  PendingEvent &e = pending[(head + pendingCount) % MAX_PENDING];
  e.eventType = type;
  e.epc = epc;
  e.rssi = rssi;
  e.eventMs = now;
  pendingCount++;
  Serial.printf("Eventi in attesa di invio: %u\n", pendingCount);
}

void dropFirstEvent() {
  head = (head + 1) % MAX_PENDING;
  pendingCount--;
}

void sendFirstEvent() {
  const PendingEvent &e = pending[head];
  char json[220];
  snprintf(json, sizeof(json),
           "{\"lettore\":\"%s\",\"evento\":\"%s\",\"epc\":\"%s\",\"rssi\":%d,"
           "\"tempo_ms\":%lu,\"boot_id\":\"%s\"}",
           DEVICE_ID, e.eventType, e.epc, e.rssi, (unsigned long)e.eventMs, bootId.c_str());

  HTTPClient http;
  if (!beginRequest(http, url("/api/eventi"))) {
    Serial.println("Errore apertura URL");
    return;
  }
  http.addHeader("Content-Type", "application/json");
  const int status = http.POST((uint8_t *)json, strlen(json));
  const String body = (status > 0) ? http.getString() : "";
  endRequest(http);

  if (status >= 200 && status < 300) {
    Serial.printf("HTTP POST -> %d %s\n", status, body.c_str());
    dropFirstEvent();
    sendDelay = INVIO_MIN_MS;
    // Il server ha scartato l'evento perche' i sensori sono spenti: allineati subito.
    bool ignorato;
    if (jsonBool(body, "ignorato", ignorato) && ignorato) statoDaChiedere = true;
    return;
  }

  printNetError("Invio evento", status, body);
  if (status == 400) {
    // Dati rifiutati: riprovare non serve e bloccherebbe la coda.
    Serial.println("Evento non valido: scartato");
    dropFirstEvent();
    return;
  }
  // Rete assente, server in avvio o chiave errata: riprova sempre piu' lentamente.
  sendDelay = min(sendDelay * 2, INVIO_MAX_MS);
  Serial.printf("Nuovo tentativo tra %lu ms\n", (unsigned long)sendDelay);
}

// ---------------------------------------------------------------------------
// Lettura RFID
// ---------------------------------------------------------------------------
void handleLine(String line) {
  // Formato del lettore: TAG,<EPC>,<RSSI>
  line.trim();
  if (!line.startsWith("TAG,")) return;
  const int sep = line.indexOf(',', 4);
  if (sep < 0) return;
  const String epc = line.substring(4, sep);
  const int rssi = line.substring(sep + 1).toInt();
  const uint32_t now = millis();
  for (Visitor &v : visitors) {
    if (epc != v.epc) continue;
    v.lastSeen = now;
    v.lastRssi = rssi;
    if (!v.detected && ++v.hits >= LETTURE_CONFERMA) {
      v.detected = true;
      reportEvent("ENTRATA_NEL_RAGGIO", v.epc, rssi);
    }
    return;
  }
  Serial.println("Tag sconosciuto: " + epc);
}

void readRfid() {
  while (rfid.available()) {
    const char c = (char)rfid.read();
    if (!sensorsOn) continue;
    if (c == '\n') {
      handleLine(lineBuffer);
      lineBuffer = "";
    } else if (c != '\r') {
      if (lineBuffer.length() < MAX_LINEA) lineBuffer += c;
      else lineBuffer = "";   // riga troppo lunga: scartata
    }
  }
}

void checkAbsences(uint32_t now) {
  if (!sensorsOn) return;
  for (Visitor &v : visitors) {
    if (v.hits && (now - v.lastSeen > TIMEOUT_ASSENZA_MS)) {
      if (v.detected) reportEvent("USCITA_DAL_RAGGIO", v.epc, v.lastRssi);
      v.hits = 0;
      v.detected = false;
    }
  }
}

// ---------------------------------------------------------------------------
// Wi-Fi
// ---------------------------------------------------------------------------
bool ensureWiFi(uint32_t now) {
  const bool connesso = WiFi.status() == WL_CONNECTED;
  if (connesso && !wifiEraConnesso) {
    Serial.print("Wi-Fi connesso, IP: ");
    Serial.println(WiFi.localIP());
    statoDaChiedere = true;   // dopo una riconnessione riallinea lo stato dei sensori
  }
  wifiEraConnesso = connesso;
  if (connesso) return true;
  if (now - lastWifiRetry >= WIFI_RETRY_MS) {
    lastWifiRetry = now;
    Serial.println("Wi-Fi assente: riconnessione in corso...");
    WiFi.disconnect();
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  }
  return false;
}

// ---------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_LED, LOW);
  pinMode(PIN_RFID_EN, OUTPUT);
  pinMode(PIN_LED_STATO, OUTPUT);
  // Buffer ampio: durante una richiesta HTTP lenta il loop e' fermo e le letture si accumulano
  rfid.setRxBufferSize(4096);
  rfid.begin(115200, SERIAL_8N1, PIN_RFID_RX, PIN_RFID_TX);
  lineBuffer.reserve(MAX_LINEA + 1);
  bootId = String((uint32_t)esp_random(), HEX);

  Serial.printf("=== MUSEO RFID - %s ===\n", DEVICE_ID);
  Serial.println("ESP32 + FM-506 virtuale -> Wi-Fi -> Flask");
  Serial.println("Solo dati fittizi, non usare codici reali nel test pubblico.");
  setSensors(true);

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("Connessione a Wi-Fi");
  const uint32_t startWifi = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startWifi < 10000) {
    delay(250);
    Serial.print(".");
  }
  Serial.println(WiFi.status() == WL_CONNECTED ? "" : " timeout iniziale, riprovo nel loop.");
  lastWifiRetry = millis();
}

void loop() {
  readRfid();
  const uint32_t now = millis();
  checkAbsences(now);

  if (ledUntil && (int32_t)(now - ledUntil) >= 0) {
    digitalWrite(PIN_LED, LOW);
    ledUntil = 0;
  }

  // Al massimo una richiesta HTTP per giro, cosi' il lettore resta reattivo.
  if (ensureWiFi(now) && configOk()) {
    if (statoDaChiedere || now - lastStatePoll >= POLL_STATO_MS) {
      statoDaChiedere = false;
      lastStatePoll = now;
      pollSensorState();
    } else if (pendingCount && now - lastSendAttempt >= sendDelay) {
      lastSendAttempt = now;
      sendFirstEvent();
    }
  }
  delay(10);
}

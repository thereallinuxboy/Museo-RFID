#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClient.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>

const char *SERVER_URL = "https://prova-df26.onrender.com/api/eventi";
const char *STATUS_URL = "https://prova-df26.onrender.com/api/sensori/stato";
// Metti qui la NUOVA chiave (la stessa di RFID_API_KEY su Render).
// Se il progetto Wokwi e' pubblico, la chiave e' visibile a tutti.
const char *API_KEY = "9xY6puoLHmw9MMmhTkmd5rB5EP9xIA24QGS8ljp4ZTI";

const char *WIFI_SSID = "Wokwi-GUEST";
// Una copia dello sketch per ogni sala: ESP32_SALA_A, ESP32_SALA_B oppure ESP32_SALA_C
const char *DEVICE_ID = "ESP32_SALA_B";
constexpr int PIN_RFID_RX = 16;
constexpr int PIN_RFID_TX = 17;
constexpr int PIN_LED = 2;
constexpr int PIN_RFID_EN = 4;
constexpr int PIN_LED_STATO = 5;
constexpr uint32_t TIMEOUT_ASSENZA_MS = 4000;
constexpr uint32_t POLL_STATO_MS = 15000;
constexpr uint32_t INTERVALLO_INVIO_MS = 600;
constexpr uint8_t LETTURE_CONFERMA = 2;
constexpr uint8_t MAX_PENDING = 16;

HardwareSerial rfid(2);
WiFiClientSecure globalTls;
String lineBuffer;
String bootId;
bool sensorsOn = false;
uint32_t ledUntil = 0;
uint32_t lastSendAttempt = 0;
uint32_t lastWifiRetry = 0;
uint32_t lastStatePoll = 0;

struct Visitor {
  const char *epc;
  uint32_t lastSeen;
  uint8_t hits;
  bool detected;
};
Visitor visitors[] = {
  {"E2000017221101441890A001", 0, 0, false},
  {"E2000017221101441890A002", 0, 0, false},
  {"E2000017221101441890A003", 0, 0, false},
};

struct PendingEvent {
  String eventType;
  String epc;
  int rssi;
  uint32_t eventMs;
};
PendingEvent pending[MAX_PENDING];
uint8_t head = 0;
uint8_t pendingCount = 0;

bool beginRequest(HTTPClient &http, WiFiClient &plain, const String &url) {
  globalTls.stop();
  bool started = false;
  if (url.startsWith("https://")) {
    globalTls.setInsecure();
    globalTls.setTimeout(15);
    started = http.begin(globalTls, url);
  } else {
    started = http.begin(plain, url);
  }
  if (started) {
    http.setReuse(false);
    http.setTimeout(15000);
  }
  return started;
}

void printNetError(const char *ctx, int status) {
  char sslErr[128] = {0};
  globalTls.lastError(sslErr, sizeof(sslErr));
  Serial.printf("%s fallito -> HTTP %d (%s) | SSL: %s\n",
                ctx, status, HTTPClient::errorToString(status).c_str(), sslErr);
}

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

bool configOk() {
  static bool avvisato = false;
  const bool ok = String(API_KEY).indexOf("INSERISCI") < 0 &&
                  String(SERVER_URL).indexOf("INSERISCI") < 0;
  if (!ok && !avvisato) {
    avvisato = true;
    Serial.println("Configura SERVER_URL e API_KEY in sketch.ino prima di inviare");
  }
  return ok;
}

void pollSensorState() {
  if (WiFi.status() != WL_CONNECTED || !configOk()) return;
  HTTPClient http;
  WiFiClient plainClient;
  if (!beginRequest(http, plainClient, String(STATUS_URL))) return;
  http.addHeader("X-API-Key", API_KEY);
  http.addHeader("Connection", "close");
  int status = http.GET();
  String body = (status > 0) ? http.getString() : "";
  http.end();
  globalTls.stop();
  if (status != 200) {
    printNetError("Stato sensori", status);
    return;
  }
  int key = body.indexOf("\"attivo\"");
  if (key < 0) return;
  int colon = body.indexOf(':', key);
  if (colon < 0) return;
  String value = body.substring(colon + 1);
  value.trim();
  setSensors(value.startsWith("true"));
}

void reportEvent(const char *type, const char *epc, int rssi) {
  uint32_t now = millis();
  Serial.printf("EVENTO %s | EPC=%s | RSSI=%d | ms=%lu\n", type, epc, rssi, (unsigned long)now);
  digitalWrite(PIN_LED, HIGH);
  ledUntil = now + 130;
  if (pendingCount >= MAX_PENDING) {
    Serial.println("CODA PIENA: evento scartato (solo demo)");
    return;
  }
  uint8_t i = (head + pendingCount) % MAX_PENDING;
  pending[i].eventType = type;
  pending[i].epc = epc;
  pending[i].rssi = rssi;
  pending[i].eventMs = now;
  pendingCount++;
  Serial.printf("Eventi in attesa di invio: %u\n", pendingCount);
}

void handleLine(String line) {
  line.trim();
  if (!line.startsWith("TAG,")) return;
  const int sep = line.indexOf(',', 4);
  if (sep < 0) return;
  String epc = line.substring(4, sep);
  const int rssi = line.substring(sep + 1).toInt();
  const uint32_t now = millis();
  for (Visitor &v : visitors) {
    if (epc != v.epc) continue;
    v.lastSeen = now;
    if (!v.detected) {
      if (v.hits < LETTURE_CONFERMA) v.hits++;
      if (v.hits >= LETTURE_CONFERMA) {
        v.detected = true;
        reportEvent("ENTRATA_NEL_RAGGIO", v.epc, rssi);
      }
    }
    return;
  }
  Serial.println("Tag sconosciuto: " + epc);
}

void ensureWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  const uint32_t now = millis();
  if (now - lastWifiRetry < 7000) return;
  lastWifiRetry = now;
  Serial.println("Wi-Fi assente: riconnessione in corso...");
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, "");
}

bool sendFirstEvent() {
  if (!pendingCount || WiFi.status() != WL_CONNECTED || !configOk()) return false;
  PendingEvent &e = pending[head];
  String json = "{\"lettore\":\"" + String(DEVICE_ID) + "\",\"evento\":\"" + e.eventType +
    "\",\"epc\":\"" + e.epc + "\",\"rssi\":" + String(e.rssi) +
    ",\"tempo_ms\":" + String(e.eventMs) + ",\"boot_id\":\"" + bootId + "\"}";

  HTTPClient http;
  WiFiClient plainClient;
  if (!beginRequest(http, plainClient, String(SERVER_URL))) {
    Serial.println("Errore apertura URL");
    return false;
  }
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-API-Key", API_KEY);
  http.addHeader("Connection", "close");
  int status = http.POST(json);
  String response = (status > 0) ? http.getString() : "";
  http.end();
  globalTls.stop();
  if (status >= 200 && status < 300) {
    Serial.printf("HTTP POST -> %d %s\n", status, response.c_str());
    head = (head + 1) % MAX_PENDING;
    pendingCount--;
    return true;
  }
  printNetError("Invio evento", status);
  return false;
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_LED, LOW);
  pinMode(PIN_RFID_EN, OUTPUT);
  pinMode(PIN_LED_STATO, OUTPUT);
  rfid.setRxBufferSize(1024);
  rfid.begin(115200, SERIAL_8N1, PIN_RFID_RX, PIN_RFID_TX);
  lineBuffer.reserve(100);
  bootId = String((uint32_t)esp_random(), HEX);
  Serial.println("=== MUSEO RFID FASE 3 ===");
  Serial.println("ESP32 + FM-506 virtuale -> Wi-Fi -> Flask");
  Serial.println("Solo dati fittizi, non usare codici reali nel test pubblico.");
  setSensors(true);

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, "");
  Serial.print("Connessione a Wi-Fi");
  uint32_t startWifi = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startWifi < 10000) {
    delay(250);
    Serial.print(".");
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print(" Connesso! IP: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println(" Timeout iniziale, riprovo nel loop.");
  }
}

void loop() {
  while (rfid.available()) {
    const char c = (char)rfid.read();
    if (!sensorsOn) continue;
    if (c == '\n') {
      handleLine(lineBuffer);
      lineBuffer = "";
    } else if (c != '\r') {
      if (lineBuffer.length() < 95) lineBuffer += c;
      else lineBuffer = "";
    }
  }
  const uint32_t now = millis();
  if (sensorsOn) {
    for (Visitor &v : visitors) {
      if (v.hits && (now - v.lastSeen > TIMEOUT_ASSENZA_MS)) {
        if (v.detected) reportEvent("USCITA_DAL_RAGGIO", v.epc, 0);
        v.hits = 0;
        v.detected = false;
      }
    }
  }
  if (ledUntil && (int32_t)(now - ledUntil) >= 0) {
    digitalWrite(PIN_LED, LOW);
    ledUntil = 0;
  }
  ensureWiFi();
  if (pendingCount && (now - lastSendAttempt >= INTERVALLO_INVIO_MS)) {
    lastSendAttempt = now;
    sendFirstEvent();
  } else if (!pendingCount && (now - lastStatePoll >= POLL_STATO_MS)) {
    lastStatePoll = now;
    pollSensorState();
  }
  delay(10);
}
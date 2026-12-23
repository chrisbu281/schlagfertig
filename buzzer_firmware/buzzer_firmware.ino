/*
 * Schlagfertig Quiz – ESP32-C6 Buzzer Firmware v2
 *
 * Erststart / Reset: LED Lila blinkt → Hotspot "Buzzer-N" offen
 *   → QR-Code scannen → Konfigurationsseite → WLAN eingeben → fertig
 *
 * Normalbetrieb: LED Grün → Spielbereit
 *
 * Reset (WLAN-Daten löschen): RGB-Taster 10 s halten → LED Rot blinkt schnell
 *
 * Verdrahtung:
 *   GPIO  6 → RGB-Taster ①  (GND an ②)   – Sleep (3 s) / Reset (10 s)
 *   GPIO  7 → LED Rot−       (150–330Ω)
 *   GPIO  8 → LED Grün−      (150–330Ω)
 *   GPIO  9 → LED Blau−      (150–330Ω)
 *   GPIO 10 → Buzzer-Knopf   (GND an Pin 2) – Spielsignal
 *   GPIO  4 → CHRG  (TC4056A, Active-Low, 10kΩ Pull-Up)
 *   GPIO  5 → STDBY (TC4056A, Active-Low, 10kΩ Pull-Up)
 *
 * Benötigte Bibliotheken (Arduino IDE → Bibliotheken verwalten):
 *   - "WebSockets" von Markus Sattler  (enthält WebSocketsClient)
 *   - "ArduinoJson" von Benoit Blanchon
 */

#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include <HTTPUpdate.h>
#include "esp_sleep.h"
#include "driver/gpio.h"
#include "captive_portal.h"
#include "config.h"

// ═══════════════════════════════════
//  Pins
// ═══════════════════════════════════
#define PIN_BTN    6   // RGB-Taster: Sleep / Reset
#define PIN_BUZZ  10   // Großer Buzzer-Knopf: Spielsignal
#define PIN_R      7
#define PIN_G      8
#define PIN_B      9
#define PIN_CHRG   4
#define PIN_STDBY  5

// ═══════════════════════════════════
//  Konfiguration
// ═══════════════════════════════════
#define AP_PASSWORT     "schlagfertig"   // Passwort des Setup-Hotspots
#define MDNS_HOST       "schlagfertig"   // Server: schlagfertig.local
static const IPAddress AP_IP(192, 168, 4, 1);
static const IPAddress AP_MASK(255, 255, 255, 0);

// ═══════════════════════════════════
//  Timing
// ═══════════════════════════════════
static const unsigned long SLEEP_HOLD_MS  =  3000UL;
static const unsigned long RESET_HOLD_MS  = 10000UL;
static const unsigned long DEBOUNCE_MS    =    40UL;
static const unsigned long BLINK_SCHNELL  =   200UL;
static const unsigned long BLINK_LANGSAM  =   700UL;
static const unsigned long BOOT_DAUER_MS  =  1000UL;
static const unsigned long WLAN_TIMEOUT   = 20000UL;
static const unsigned long MDNS_TIMEOUT   = 15000UL;

// ═══════════════════════════════════
//  Zustände
// ═══════════════════════════════════
enum class Status {
  BOOT,
  AP_SETUP,   // Lila blinkt – WLAN-Konfiguration nötig
  WLAN,       // Blau schnell – WLAN verbinden
  MDNS,       // Blau langsam – Server suchen
  BEREIT,     // Grün (oder Ladefarbe)
  ERSTER,     // Weiß blinkend – ich war erster!
  GESPERRT,   // Rot – gesperrt
  SCHLAFEN
};

// ═══════════════════════════════════
//  Globale Objekte
// ═══════════════════════════════════
Preferences      prefs;
WebServer        webServer(80);
DNSServer        dnsServer;
WebSocketsClient ws;

Status status      = Status::BOOT;
String serverIP    = "";
bool   wsConnected = false;

bool warteschlangeLeer = true;
bool ichBinErster      = false;

// Button PIN_BTN (Entprellung)
bool          btnRohVorig    = true;
unsigned long btnAenderung   = 0;
bool          btnGedrückt    = false;
unsigned long btnPressZeit   = 0;
bool          holdAusgeloest = false;
bool          btnStabil      = false;

// Button PIN_BUZZ (Entprellung)
static bool          buzzRohVorig  = true;
static bool          buzzGedrückt  = false;
static unsigned long buzzAenderung = 0;

// LED
unsigned long blinkZeit    = 0;
bool          blinkPhase   = false;
int           ersterZaehler = 0;

unsigned long bootZeit      = 0;
unsigned long wlanStartZeit = 0;
unsigned long mdnsStartZeit = 0;
unsigned long letzterPing   = 0;
static const unsigned long PING_INTERVAL = 30000UL;

int           scanAnzahl = -1;

// ═══════════════════════════════════
//  LED-Hilfsfunktionen (Common Anode)
// ═══════════════════════════════════
void led(bool r, bool g, bool b) {
  digitalWrite(PIN_R, r ? LOW : HIGH);
  digitalWrite(PIN_G, g ? LOW : HIGH);
  digitalWrite(PIN_B, b ? LOW : HIGH);
}

// ═══════════════════════════════════
//  Buzz an Server senden
// ═══════════════════════════════════
void sendSioEvent(const char* event, JsonDocument& dataDoc) {
  String dataStr;
  serializeJson(dataDoc, dataStr);
  ws.sendTXT(String("42[\"") + event + "\"," + dataStr + "]");
}

void buzzSenden() {
  if (!wsConnected) return;
  JsonDocument doc;
  JsonObject data = doc.to<JsonObject>();
  data["nr"] = BUZZER_NR;
  data["ms"] = millis();
  sendSioEvent("buzzer_gedrueckt", doc);
}

// ═══════════════════════════════════
//  Heartbeat an Server senden
// ═══════════════════════════════════
void sendHeartbeat() {
  if (!wsConnected) return;
  JsonDocument doc;
  JsonObject data = doc.to<JsonObject>();
  data["nr"]      = BUZZER_NR;
  data["rssi"]    = WiFi.RSSI();
  #ifdef USB_BETRIEB
  data["laedt"]   = false;
  data["voll"]    = false;
  #else
  data["laedt"]   = (digitalRead(PIN_CHRG)  == LOW);
  data["voll"]    = (digitalRead(PIN_STDBY) == LOW);
  #endif
  data["version"] = FIRMWARE_VERSION;
  sendSioEvent("buzzer_ping", doc);
}

// ═══════════════════════════════════
//  OTA-Update (HTTP)
// ═══════════════════════════════════
void otaUpdate(String url) {
  Serial.println("OTA Start: " + url);
  // Blau pulsieren während Update
  led(false, false, true);
  WiFiClient client;
  httpUpdate.setLedPin(LED_BUILTIN, LOW);
  t_httpUpdate_return ret = httpUpdate.update(client, url);
  if (ret != HTTP_UPDATE_OK) {
    Serial.printf("OTA Fehler: %d\n", ret);
    status = Status::BEREIT;
    blinkZeit = millis();
  }
  // Bei HTTP_UPDATE_OK startet der ESP automatisch neu
}

// ═══════════════════════════════════
//  Deep Sleep
// ═══════════════════════════════════
void schlafen() {
  led(false, false, false);
  delay(100);
  // Button muss losgelassen sein, bevor wir schlafen (LOW-Level wakeup)
  while (digitalRead(PIN_BTN) == LOW) { delay(10); }
  delay(200);
  // GPIO-Hold: hält den PULLUP während Deep Sleep aufrecht,
  // sonst floated der Pin auf LOW und der ESP wacht sofort wieder auf.
  gpio_hold_en((gpio_num_t)PIN_BTN);
  gpio_wakeup_enable((gpio_num_t)PIN_BTN, GPIO_INTR_LOW_LEVEL);
  esp_sleep_enable_gpio_wakeup();
  esp_deep_sleep_start();
}

// ═══════════════════════════════════
//  WLAN-Daten löschen und neu starten
// ═══════════════════════════════════
void resetWifi() {
  // Rotes Blinken als Rückmeldung
  for (int i = 0; i < 6; i++) {
    led(true, false, false); delay(120);
    led(false, false, false); delay(120);
  }
  prefs.begin("wifi", false);
  prefs.clear();
  prefs.end();
  ESP.restart();
}

// ═══════════════════════════════════
//  Captive-Portal Web-Server
// ═══════════════════════════════════
void handleRoot() {
  String page = FPSTR(PORTAL_HTML);
  page.replace("%NR%", String(BUZZER_NR));
  webServer.send(200, "text/html; charset=utf-8", page);
}

void handleScan() {
  String json = "[";
  if (scanAnzahl > 0) {
    bool first = true;
    for (int i = 0; i < scanAnzahl; i++) {
      if (WiFi.SSID(i).length() == 0) continue;
      if (!first) json += ",";
      json += "{\"ssid\":\"" + WiFi.SSID(i) +
              "\",\"rssi\":" + WiFi.RSSI(i) + "}";
      first = false;
    }
  }
  json += "]";
  webServer.send(200, "application/json", json);
}

void handleSave() {
  String ssid = webServer.arg("ssid");
  String pass = webServer.arg("password");
  if (ssid.length() > 0) {
    prefs.begin("wifi", false);
    prefs.putString("ssid", ssid);
    prefs.putString("pass", pass);
    prefs.end();
    webServer.send(200, "text/html; charset=utf-8", FPSTR(PORTAL_SAVING));
    delay(1500);
    ESP.restart();
  } else {
    webServer.sendHeader("Location", "/");
    webServer.send(302, "text/plain", "");
  }
}

void handleCaptive() {
  webServer.sendHeader("Location", "http://192.168.4.1/");
  webServer.send(302, "text/plain", "");
}

void startAP() {
  status = Status::AP_SETUP;
  blinkZeit = millis();

  // WiFi-Scan starten (AP_STA = AP + Scan gleichzeitig)
  WiFi.mode(WIFI_AP_STA);
  WiFi.softAPConfig(AP_IP, AP_IP, AP_MASK);
  String apSSID = "Buzzer-" + String(BUZZER_NR);
  WiFi.softAP(apSSID.c_str(), AP_PASSWORT);
  WiFi.scanNetworks(true);  // async

  // DNS: alle Anfragen → 192.168.4.1
  dnsServer.start(53, "*", AP_IP);

  // Web-Server Routen
  webServer.on("/",        HTTP_GET,  handleRoot);
  webServer.on("/setup",   HTTP_GET,  handleRoot);
  webServer.on("/scan",    HTTP_GET,  handleScan);
  webServer.on("/save",    HTTP_POST, handleSave);
  // Captive-Portal-Erkennung (iOS, Android, Windows)
  webServer.on("/hotspot-detect.html",         HTTP_GET, handleCaptive);
  webServer.on("/library/test/success.html",   HTTP_GET, handleCaptive);
  webServer.on("/generate_204",                HTTP_GET, handleCaptive);
  webServer.on("/gen_204",                     HTTP_GET, handleCaptive);
  webServer.on("/connecttest.txt",             HTTP_GET, handleCaptive);
  webServer.on("/ncsi.txt",                    HTTP_GET, handleCaptive);
  webServer.on("/redirect",                    HTTP_GET, handleCaptive);
  webServer.onNotFound(handleCaptive);
  webServer.begin();

  Serial.printf("AP gestartet: Buzzer-%d  PW: %s\n", BUZZER_NR, AP_PASSWORT);
}

// ═══════════════════════════════════
//  WebSocket Callback (Socket.IO manuell)
// ═══════════════════════════════════
void wsEvent(WStype_t type, uint8_t* payload, size_t len) {
  switch (type) {

    case WStype_CONNECTED:
      // Socket.IO CONNECT zum Default-Namespace senden
      ws.sendTXT("40");
      Serial.println("WebSocket verbunden, sende Socket.IO CONNECT...");
      break;

    case WStype_DISCONNECTED:
      wsConnected = false;
      status        = Status::MDNS;
      blinkZeit     = millis();
      mdnsStartZeit = millis();
      Serial.println("WebSocket getrennt");
      break;

    case WStype_TEXT: {
      String msg = String((char*)payload);

      // Engine.IO Ping → Pong
      if (msg == "2") { ws.sendTXT("3"); return; }

      // Socket.IO CONNECT bestätigt → BEREIT
      if (msg.startsWith("40")) {
        wsConnected = true;
        status      = Status::BEREIT;
        blinkZeit   = millis();
        letzterPing = 0;
        Serial.println("Socket.IO verbunden – BEREIT");
        sendHeartbeat();
        return;
      }

      // Socket.IO EVENT
      if (msg.startsWith("42")) {
        String json = msg.substring(2);
        JsonDocument doc;
        if (deserializeJson(doc, json) != DeserializationError::Ok) return;
        String evt = doc[0] | "";

        if (evt == "state_update") {
          JsonArray wq = doc[1]["warteschlange"].as<JsonArray>();
          warteschlangeLeer = (wq.size() == 0);
          ichBinErster = (!warteschlangeLeer &&
                          wq[0]["nr"].as<int>() == BUZZER_NR);
          if (warteschlangeLeer) {
            status = Status::BEREIT;
          } else if (ichBinErster) {
            if (status != Status::ERSTER) {
              status        = Status::ERSTER;
              ersterZaehler = 0;
              blinkPhase    = true;
              blinkZeit     = millis();
            }
          } else {
            status = Status::GESPERRT;
          }
        }

        if (evt == "buzzer_freigeben" || evt == "buzzer_status_reset") {
          warteschlangeLeer = true;
          ichBinErster      = false;
          status            = Status::BEREIT;
          blinkZeit         = millis();
        }

        if (evt == "test_buzzer") {
          int zielNr = doc[1]["nr"] | 0;
          if (zielNr == 0 || zielNr == BUZZER_NR) {
            for (int i = 0; i < 3; i++) {
              led(true, true, true); delay(150);
              led(false, false, false); delay(150);
            }
            blinkZeit = millis();
          }
        }

        if (evt == "ota_start") {
          String url = doc[1]["url"] | "";
          if (url.length() > 0) otaUpdate(url);
        }
      }
      break;
    }

    default: break;
  }
}

// ═══════════════════════════════════
//  LED-Ausgabe je Status
// ═══════════════════════════════════
void ledAktualisieren() {
  unsigned long jetzt = millis();

  switch (status) {

    case Status::BOOT:
      led(true, true, true);
      break;

    case Status::AP_SETUP:
      // Lila (Rot + Blau) blinkt langsam
      if (jetzt - blinkZeit >= BLINK_LANGSAM) {
        blinkZeit  = jetzt;
        blinkPhase = !blinkPhase;
      }
      led(blinkPhase, false, blinkPhase);
      break;

    case Status::WLAN:
      // Blau schnell
      if (jetzt - blinkZeit >= BLINK_SCHNELL) {
        blinkZeit  = jetzt;
        blinkPhase = !blinkPhase;
      }
      led(false, false, blinkPhase);
      break;

    case Status::MDNS:
      // Blau langsam
      if (jetzt - blinkZeit >= BLINK_LANGSAM) {
        blinkZeit  = jetzt;
        blinkPhase = !blinkPhase;
      }
      led(false, false, blinkPhase);
      break;

    case Status::BEREIT: {
      #ifdef USB_BETRIEB
      led(false, true, false); // Grün = bereit (kein Akku)
      #else
      bool laedt = (digitalRead(PIN_CHRG)  == LOW);
      bool voll  = (digitalRead(PIN_STDBY) == LOW);
      if (laedt && !voll) {
        if (jetzt - blinkZeit >= BLINK_LANGSAM) {
          blinkZeit  = jetzt;
          blinkPhase = !blinkPhase;
        }
        led(blinkPhase, false, false);
      } else if (voll) {
        led(false, true, true);  // Cyan = voll geladen
      } else {
        led(false, true, false); // Grün = bereit
      }
      #endif
      break;
    }

    case Status::ERSTER:
      if (ersterZaehler < 6) {
        unsigned long interval = blinkPhase ? 100UL : 150UL;
        if (jetzt - blinkZeit >= interval) {
          blinkZeit = jetzt;
          blinkPhase = !blinkPhase;
          ersterZaehler++;
        }
        led(blinkPhase, blinkPhase, blinkPhase);
      } else {
        led(true, true, true);
      }
      break;

    case Status::GESPERRT:
      led(true, false, false);
      break;

    case Status::SCHLAFEN:
      led(false, false, false);
      break;
  }
}

// ═══════════════════════════════════
//  RGB-Taster: Sleep / Reset (GPIO6)
// ═══════════════════════════════════
void buttonAktualisieren() {
  unsigned long jetzt = millis();

  bool rohGedrückt = (digitalRead(PIN_BTN) == LOW);

  if (rohGedrückt != btnRohVorig) {
    btnAenderung = jetzt;
    btnRohVorig  = rohGedrückt;
  }
  if (jetzt - btnAenderung < DEBOUNCE_MS) return;

  bool jetzStabil = rohGedrückt;

  if (jetzStabil && !btnGedrückt) {
    btnGedrückt    = true;
    btnPressZeit   = jetzt;
    holdAusgeloest = false;
    Serial.printf("[BTN] Gedrückt, millis=%lu\n", jetzt);

  } else if (!jetzStabil && btnGedrückt) {
    unsigned long gehalten = jetzt - btnPressZeit;
    btnGedrückt = false;
    Serial.printf("[BTN] Losgelassen nach %lu ms\n", gehalten);

  } else if (jetzStabil && btnGedrückt && !holdAusgeloest) {
    unsigned long gehalten = jetzt - btnPressZeit;
    if (gehalten % 500 < 20) {
      Serial.printf("[BTN] Hält seit %lu ms, Status=%d\n", gehalten, (int)status);
    }

    if (gehalten >= RESET_HOLD_MS) {
      holdAusgeloest = true;
      resetWifi();
    } else if (gehalten >= SLEEP_HOLD_MS) {
      Serial.printf("[BTN] 3s Hold → schlafen\n");
      holdAusgeloest = true;
      status = Status::SCHLAFEN;
      schlafen();
    }
  }

  btnStabil = jetzStabil;
}

// ═══════════════════════════════════
//  Buzzer-Knopf: Spielsignal (GPIO10)
// ═══════════════════════════════════
void buzzerKnopfAktualisieren() {
  unsigned long jetzt = millis();

  bool rohGedrückt = (digitalRead(PIN_BUZZ) == LOW);

  if (rohGedrückt != buzzRohVorig) {
    buzzAenderung = jetzt;
    buzzRohVorig  = rohGedrückt;
  }
  if (jetzt - buzzAenderung < DEBOUNCE_MS) return;

  bool jetzStabil = rohGedrückt;

  if (jetzStabil && !buzzGedrückt) {
    buzzGedrückt = true;
    Serial.printf("Buzzer gedrückt! Status=%d wsConn=%d\n",
                  (int)status, (int)wsConnected);
    if (status == Status::BEREIT) {
      buzzSenden();
    }
  } else if (!jetzStabil && buzzGedrückt) {
    buzzGedrückt = false;
  }
}

// ═══════════════════════════════════
//  Setup
// ═══════════════════════════════════
void setup() {
  Serial.begin(115200);

  // Nach Deep-Sleep via GPIO aufgewacht: warten bis Button losgelassen ist,
  // damit der Aufwach-Druck nicht als neuer Kurz-Druck (→ Schlafen) gilt.
  if (esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_GPIO) {
    gpio_hold_dis((gpio_num_t)PIN_BTN);
    delay(200);
    pinMode(PIN_BTN, INPUT_PULLUP);
    Serial.printf("[WAKE] GPIO-Wakeup, warte auf Button-Release...\n");
    int warteMs = 0;
    while (digitalRead(PIN_BTN) == LOW) { delay(10); warteMs += 10; }
    Serial.printf("[WAKE] Button losgelassen nach %d ms\n", warteMs);
    delay(300);
  }

  pinMode(PIN_BTN,   INPUT_PULLUP);
  pinMode(PIN_BUZZ,  INPUT_PULLUP);
  pinMode(PIN_R,     OUTPUT);
  pinMode(PIN_G,     OUTPUT);
  pinMode(PIN_B,     OUTPUT);
  pinMode(PIN_CHRG,  INPUT);
  pinMode(PIN_STDBY, INPUT);

  led(true, true, true);  // Weiß beim Boot
  bootZeit = millis();
  status   = Status::BOOT;

  Serial.printf("Buzzer %d startet...\n", BUZZER_NR);
}

// ═══════════════════════════════════
//  Loop
// ═══════════════════════════════════
void loop() {
  unsigned long jetzt = millis();

  // ── Boot-Pause ──
  if (status == Status::BOOT) {
    led(true, true, true);
    if (jetzt - bootZeit >= BOOT_DAUER_MS) {
      // Gespeicherte WLAN-Daten prüfen
      prefs.begin("wifi", true);
      String ssid = prefs.getString("ssid", "");
      String pass = prefs.getString("pass", "");
      prefs.end();

      if (ssid.length() > 0) {
        // Gespeicherte Daten → WLAN verbinden
        Serial.printf("WLAN: %s\n", ssid.c_str());
        WiFi.mode(WIFI_STA);
        WiFi.begin(ssid.c_str(), pass.c_str());
        status       = Status::WLAN;
        wlanStartZeit = jetzt;
        blinkZeit     = jetzt;
      } else {
        // Keine Daten → Hotspot aufmachen
        startAP();
      }
    }
    return;
  }

  // ── AP-Setup-Modus ──
  if (status == Status::AP_SETUP) {
    // Scan-Ergebnis abholen
    if (scanAnzahl < 0) {
      int n = WiFi.scanComplete();
      if (n >= 0) scanAnzahl = n;
    }
    dnsServer.processNextRequest();
    webServer.handleClient();
    buttonAktualisieren();
    ledAktualisieren();
    return;
  }

  // ── WLAN verbinden ──
  if (status == Status::WLAN) {
    if (WiFi.status() == WL_CONNECTED) {
      Serial.print("WLAN verbunden: ");
      Serial.println(WiFi.localIP());
      status        = Status::MDNS;
      mdnsStartZeit = jetzt;
      blinkZeit     = jetzt;
    } else if (jetzt - wlanStartZeit >= WLAN_TIMEOUT) {
      // Timeout → AP-Modus starten (Zugangsdaten bleiben gespeichert!)
      Serial.println("WLAN-Timeout – AP-Modus");
      WiFi.disconnect();
      startAP();
    }
  }

  // ── Server verbinden (direkte IP oder mDNS-Fallback) ──
  static bool wsBegun = false;
  if (status == Status::MDNS) {
    if (WiFi.status() != WL_CONNECTED) {
      status        = Status::WLAN;
      wlanStartZeit = jetzt;
      blinkZeit     = jetzt;
      wsBegun       = false;
      wsConnected   = false;
    } else if (!wsBegun) {
      #ifdef SERVER_IP
      serverIP = SERVER_IP;
      Serial.print("Server IP (config.h): ");
      Serial.println(serverIP);
      #else
      // mDNS-Suche
      IPAddress mdnsIP;
      if (WiFi.hostByName((String(MDNS_HOST) + ".local").c_str(), mdnsIP)) {
        serverIP = mdnsIP.toString();
        Serial.print("mDNS gefunden: ");
        Serial.println(serverIP);
      } else if (jetzt - mdnsStartZeit < MDNS_TIMEOUT) {
        // Noch warten, nächster Loop-Durchlauf
      } else {
        Serial.println("mDNS Timeout – bitte SERVER_IP in config.h eintragen");
        mdnsStartZeit = jetzt; // Nochmal versuchen
      }
      #endif
      if (serverIP.length() > 0) {
        ws.onEvent(wsEvent);
        ws.begin(serverIP.c_str(), SERVER_PORT,
                 "/socket.io/?EIO=4&transport=websocket");
        ws.setReconnectInterval(5000);
        wsBegun = true;
        Serial.println("WebSocket begin()...");
      }
    }
  }

  // ── WebSocket Loop (einmal pro Iteration) ──
  if (wsBegun) {
    ws.loop();
  }

  // ── Heartbeat ──
  if (wsConnected &&
      (status == Status::BEREIT ||
       status == Status::ERSTER  ||
       status == Status::GESPERRT)) {
    if (jetzt - letzterPing >= PING_INTERVAL) {
      letzterPing = jetzt;
      sendHeartbeat();
    }
  }

  buttonAktualisieren();
  buzzerKnopfAktualisieren();
  ledAktualisieren();
}

/*
 * Schlagfertig Quiz – ESP32-C6 Buzzer Firmware
 *
 * Verdrahtung (Common Anode RGB-Taster, LOW = LED an):
 *   GPIO  6 → RGB-Taster ①ON  (COM = GND an ②)  → Ein/Aus / Deep Sleep
 *   GPIO  7 → LED Rot−    (150–330Ω)
 *   GPIO  8 → LED Grün−   (150–330Ω)
 *   GPIO  9 → LED Blau−   (150–330Ω)
 *   GPIO 10 → Großer roter Buzzer-Knopf (Pin 1; Pin 2 → GND)
 *   GPIO  4 → CHRG  (TC4056A, Active-Low, ext. 10kΩ Pull-Up)
 *   GPIO  5 → STDBY (TC4056A, Active-Low, ext. 10kΩ Pull-Up)
 *
 * RGB-Taster kurz drücken → Deep Sleep aufwecken
 * RGB-Taster 3s halten    → Deep Sleep (~15µA)
 * Buzzer-Knopf drücken    → Buzz senden (wenn Buzzer frei)
 *
 * Benötigte Bibliotheken (Arduino IDE → Bibliotheken verwalten):
 *   - "WebSockets" von Markus Sattler  (enthält SocketIOclient)
 *   - "ArduinoJson" von Benoit Blanchon
 */

#include <WiFi.h>
#include <SocketIOclient.h>
#include <ArduinoJson.h>
#include "esp_sleep.h"
#include "config.h"

// ═══════════════════════════════════
//  Pins
// ═══════════════════════════════════
#define PIN_BTN    6   // RGB-Taster: Ein/Aus / Deep Sleep
#define PIN_BUZZ  10   // Großer roter Buzzer-Knopf: Spielsignal
#define PIN_R      7
#define PIN_G      8
#define PIN_B      9
#define PIN_CHRG   4
#define PIN_STDBY  5

// ═══════════════════════════════════
//  Timing
// ═══════════════════════════════════
static const unsigned long SLEEP_HOLD_MS  = 3000UL;
static const unsigned long DEBOUNCE_MS    =   40UL;
static const unsigned long BLINK_SCHNELL  =  200UL;
static const unsigned long BLINK_LANGSAM  =  700UL;
static const unsigned long BOOT_DAUER_MS  = 1000UL;

// ═══════════════════════════════════
//  Zustände
// ═══════════════════════════════════
enum class Status {
  BOOT,       // Weiß – Startanimation
  WLAN,       // Blau schnell – WLAN-Verbindung
  SOCKET,     // Blau langsam – Server-Verbindung
  BEREIT,     // Grün – Buzzer frei (oder Ladefarbe)
  ERSTER,     // Weiß blinkend dann weiß – ich war erster!
  GESPERRT,   // Rot – jemand anderes war schneller
  SCHLAFEN    // LEDs aus → Deep Sleep
};

SocketIOclient sio;
Status status = Status::BOOT;

// Spiel-Zustand vom Server
bool warteschlangeLeer = true;
bool ichBinErster      = false;

// Button-Entprellung
bool          btnStabil     = false;  // true = gedrückt
bool          btnRohVorig   = true;   // HIGH = nicht gedrückt
unsigned long btnAenderung  = 0;
bool          btnGedrücktVar = false;
unsigned long btnPressZeit  = 0;
bool          holdAusgeloest = false;

// LED-Blink-Timer
unsigned long blinkZeit  = 0;
bool          blinkPhase = false;

// ERSTER-Blink-Zähler
int ersterZaehler = 0;

unsigned long bootZeit = 0;

// ═══════════════════════════════════
//  LED-Hilfsfunktionen
//  Common Anode → LOW = an, HIGH = aus
// ═══════════════════════════════════
void led(bool r, bool g, bool b) {
  digitalWrite(PIN_R, r ? LOW : HIGH);
  digitalWrite(PIN_G, g ? LOW : HIGH);
  digitalWrite(PIN_B, b ? LOW : HIGH);
}

// ═══════════════════════════════════
//  Buzz an Server senden
// ═══════════════════════════════════
void buzzSenden() {
  if (!sio.isConnected()) return;
  DynamicJsonDocument doc(128);
  JsonArray arr = doc.to<JsonArray>();
  arr.add("buzzer_gedrueckt");
  JsonObject data = arr.createNestedObject();
  data["nr"] = BUZZER_NR;
  data["ms"] = millis();
  String payload;
  serializeJson(doc, payload);
  sio.sendEVENT(payload);
}

// ═══════════════════════════════════
//  Deep Sleep
// ═══════════════════════════════════
void schlafen() {
  led(false, false, false);
  delay(100);
  // GPIO6 LOW (Tasterdruck) weckt den ESP32-C6 auf
  esp_deep_sleep_enable_gpio_wakeup(1ULL << PIN_BTN, ESP_GPIO_WAKEUP_GPIO_LOW);
  esp_deep_sleep_start();
}

// ═══════════════════════════════════
//  SocketIO Callback
// ═══════════════════════════════════
void sioEvent(socketIOmessageType_t type, uint8_t* payload, size_t len) {
  switch (type) {

    case sIOtype_CONNECT:
      status = Status::BEREIT;
      blinkZeit = millis();
      break;

    case sIOtype_DISCONNECT:
      status = Status::SOCKET;
      blinkZeit = millis();
      break;

    case sIOtype_EVENT: {
      DynamicJsonDocument doc(512);
      if (deserializeJson(doc, payload, len) != DeserializationError::Ok) break;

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
            status = Status::ERSTER;
            ersterZaehler = 0;
            blinkPhase    = true;
            blinkZeit     = millis();
          }
        } else {
          status = Status::GESPERRT;
        }
      }

      // Buzzer wieder freigeben (Moderator-Befehl)
      if (evt == "buzzer_freigeben" || evt == "buzzer_status_reset") {
        warteschlangeLeer = true;
        ichBinErster      = false;
        status            = Status::BEREIT;
        blinkZeit         = millis();
      }
      break;
    }

    default:
      break;
  }
}

// ═══════════════════════════════════
//  LED-Ausgabe je Status
// ═══════════════════════════════════
void ledAktualisieren() {
  unsigned long jetzt = millis();

  switch (status) {

    case Status::BOOT:
      led(true, true, true);  // Weiß
      break;

    case Status::WLAN:
      // Blau schnell blinken
      if (jetzt - blinkZeit >= BLINK_SCHNELL) {
        blinkZeit = jetzt;
        blinkPhase = !blinkPhase;
      }
      led(false, false, blinkPhase);
      break;

    case Status::SOCKET:
      // Blau langsam blinken
      if (jetzt - blinkZeit >= BLINK_LANGSAM) {
        blinkZeit = jetzt;
        blinkPhase = !blinkPhase;
      }
      led(false, false, blinkPhase);
      break;

    case Status::BEREIT: {
      bool laedt = (digitalRead(PIN_CHRG)  == LOW);
      bool voll  = (digitalRead(PIN_STDBY) == LOW);
      if (laedt && !voll) {
        // Rot pulsieren = lädt
        if (jetzt - blinkZeit >= BLINK_LANGSAM) {
          blinkZeit = jetzt;
          blinkPhase = !blinkPhase;
        }
        led(blinkPhase, false, false);
      } else if (voll) {
        led(false, true, true);  // Cyan = voll geladen
      } else {
        led(false, true, false); // Grün = bereit
      }
      break;
    }

    case Status::ERSTER:
      // 3× Weiß blinken (100ms an / 150ms aus), dann dauerhaft Weiß
      if (ersterZaehler < 6) {
        unsigned long interval = blinkPhase ? 100UL : 150UL;
        if (jetzt - blinkZeit >= interval) {
          blinkZeit = jetzt;
          blinkPhase = !blinkPhase;
          ersterZaehler++;
        }
        led(blinkPhase, blinkPhase, blinkPhase);
      } else {
        led(true, true, true);  // dauerhaft Weiß
      }
      break;

    case Status::GESPERRT:
      led(true, false, false);  // Rot
      break;

    case Status::SCHLAFEN:
      led(false, false, false);
      break;
  }
}

// ═══════════════════════════════════
//  RGB-Taster: Sleep / Wake (GPIO6)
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

  if (jetzStabil && !btnGedrücktVar) {
    btnGedrücktVar = true;
    btnPressZeit   = jetzt;
    holdAusgeloest = false;

  } else if (!jetzStabil && btnGedrücktVar) {
    btnGedrücktVar = false;

  } else if (jetzStabil && btnGedrücktVar && !holdAusgeloest) {
    // 3s halten → Deep Sleep
    if (jetzt - btnPressZeit >= SLEEP_HOLD_MS) {
      holdAusgeloest = true;
      status = Status::SCHLAFEN;
      schlafen();  // kehrt nicht zurück
    }
  }

  btnStabil = jetzStabil;
}

// ═══════════════════════════════════
//  Buzzer-Knopf: Spielsignal (GPIO10)
// ═══════════════════════════════════
static bool          buzzRohVorig   = true;
static bool          buzzGedrückt   = false;
static unsigned long buzzAenderung  = 0;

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
    // Flanke: Drücken → Buzz senden (nur wenn Buzzer frei)
    buzzGedrückt = true;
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

  // Pins konfigurieren
  pinMode(PIN_BTN,   INPUT_PULLUP);
  pinMode(PIN_BUZZ,  INPUT_PULLUP);
  pinMode(PIN_R,     OUTPUT);
  pinMode(PIN_G,     OUTPUT);
  pinMode(PIN_B,     OUTPUT);
  pinMode(PIN_CHRG,  INPUT);  // ext. 10kΩ Pull-Up auf 3V3
  pinMode(PIN_STDBY, INPUT);  // ext. 10kΩ Pull-Up auf 3V3

  // Boot-LED Weiß
  led(true, true, true);
  bootZeit = millis();
  status   = Status::BOOT;

  // WLAN starten (läuft im Hintergrund während Boot-Animation)
  WiFi.begin(WLAN_SSID, WLAN_PASSWORT);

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
      status    = Status::WLAN;
      blinkZeit = jetzt;
      Serial.println("WLAN verbinden...");
    }
    return;
  }

  // ── WLAN-Verbindung abwarten ──
  if (status == Status::WLAN) {
    if (WiFi.status() == WL_CONNECTED) {
      Serial.print("WLAN verbunden: ");
      Serial.println(WiFi.localIP());
      status    = Status::SOCKET;
      blinkZeit = jetzt;
      sio.begin(SERVER_IP, SERVER_PORT, "/socket.io/?EIO=4");
      sio.onEvent(sioEvent);
    }
  }

  // ── SocketIO Loop (immer) ──
  if (status != Status::WLAN) {
    sio.loop();
  }

  buttonAktualisieren();
  buzzerKnopfAktualisieren();
  ledAktualisieren();
}

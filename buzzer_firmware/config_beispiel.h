/*
 * Schlagfertig Buzzer – Konfiguration
 *
 * Diese Datei als "config.h" speichern (im gleichen Ordner).
 * config.h ist gitignored und muss nicht verändert werden,
 * da WLAN-Daten jetzt per Captive Portal eingegeben werden.
 *
 * Nur BUZZER_NR muss pro Gerät unterschiedlich sein (1, 2, 3 …)
 */

// Nummer dieses Buzzers (jeder Buzzer bekommt eine andere Nummer)
#define BUZZER_NR     1

// Port des Schlagfertig-Servers (nicht ändern)
#define SERVER_PORT   5000

// Firmware-Version (beim Flash erhöhen: "2.0.0", "2.1.0" …)
#define FIRMWARE_VERSION  "2.0.0"

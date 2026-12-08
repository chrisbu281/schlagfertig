// config_beispiel.h → Kopieren zu config.h und ausfüllen
// config.h ist in .gitignore (enthält WLAN-Passwort)

#pragma once

#define WLAN_SSID      "DeinNetzwerkname"
#define WLAN_PASSWORT  "DeinPasswort"

// IP-Adresse des Raspberry Pi (z.B. 192.168.1.42)
// Oder Hostname: "schlagfertig.local"
#define SERVER_IP      "192.168.1.42"
#define SERVER_PORT    5000

// Buzzer-Nummer (1 = Team 1, 2 = Team 2, usw.)
#define BUZZER_NR      1

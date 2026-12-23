#!/usr/bin/env python3
from flask import Flask, request, jsonify, send_from_directory, redirect, Response
from flask_socketio import SocketIO, emit
from werkzeug.utils import secure_filename
import json, os, csv, io, subprocess, urllib.request, urllib.parse, sys, threading, signal, socket
try:
    import requests as _requests
except ImportError:
    _requests = None
import spiel_100leute
import spiel_testspiel

app = Flask(__name__)
app.config['SECRET_KEY'] = 'schlagfertig2024'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

BASIS        = os.path.dirname(os.path.abspath(__file__))
KONFIG       = os.path.join(BASIS, "quiz_config.json")
STATE_DATEI  = os.path.join(BASIS, ".spiel_state")
CLOUD_KONFIG = os.path.join(BASIS, ".cloud_config.json")
GAST_FRAGEN  = os.path.join(BASIS, "fragen_default.json")
SETUP_DATEI  = os.path.join(BASIS, ".setup_fertig")
SOUNDS_DIR   = os.path.join(BASIS, "sounds")
GIFS_DIR     = os.path.join(BASIS, "gifs")
MEME_KONFIG  = os.path.join(BASIS, "meme_board.json")
FIRMWARE_DIR = os.path.join(BASIS, "firmware")
os.makedirs(SOUNDS_DIR, exist_ok=True)
os.makedirs(GIFS_DIR, exist_ok=True)
os.makedirs(FIRMWARE_DIR, exist_ok=True)

# Supabase
SUPABASE_BASE     = "https://drjdushdhzgkfkigocxd.supabase.co"
SUPABASE_SYNC     = f"{SUPABASE_BASE}/storage/v1/object/public/sync/fragen.json"

# Key aus Umgebungsvariable oder .env-Datei im Projektordner lesen
def _lade_anon_key():
    key = os.environ.get("SUPABASE_ANON_KEY", "")
    if not key:
        env_pfad = os.path.join(BASIS, ".env")
        try:
            with open(env_pfad, encoding="utf-8") as f:
                for zeile in f:
                    zeile = zeile.strip()
                    if zeile.startswith("SUPABASE_ANON_KEY="):
                        key = zeile.split("=", 1)[1].strip()
                        break
        except FileNotFoundError:
            pass
    return key

SUPABASE_ANON_KEY = _lade_anon_key()

# ── SUPABASE HELPERS ──
def _sb_headers(token=None):
    h = {"apikey": SUPABASE_ANON_KEY, "Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h

def _sb_auth(email, passwort):
    url  = f"{SUPABASE_BASE}/auth/v1/token?grant_type=password"
    body = json.dumps({"email": email, "password": passwort}).encode()
    req  = urllib.request.Request(url, data=body, headers=_sb_headers(), method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())

def _sb_refresh(refresh_token):
    url  = f"{SUPABASE_BASE}/auth/v1/token?grant_type=refresh_token"
    body = json.dumps({"refresh_token": refresh_token}).encode()
    req  = urllib.request.Request(url, data=body, headers=_sb_headers(), method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())

def _sb_fragen(access_token):
    url = f"{SUPABASE_BASE}/rest/v1/fragen?select=*&order=erstellt_am.asc"
    req = urllib.request.Request(url, headers=_sb_headers(access_token))
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())

def _konvertiere_frage(f):
    # MC-Antworten aus Einzelspalten (antwort_a/b/c/d) in Liste umwandeln
    mc_liste = [f.get("antwort_a"), f.get("antwort_b"), f.get("antwort_c"), f.get("antwort_d")]
    mc_liste = [a for a in mc_liste if a]  # leere rausfiltern
    richtig_buchstabe = (f.get("richtige_antwort") or "").upper()
    richtig_idx = {"A": 0, "B": 1, "C": 2, "D": 3}.get(richtig_buchstabe)

    # modus aus modi-Array ableiten; Supabase nutzt "multiple_choice", Pi intern "mc"
    # Fallback: wenn antwort_a vorhanden → ist MC, egal was modi sagt
    modi = f.get("modi") or []
    ist_mc = "mc" in modi or "multiple_choice" in modi or len(mc_liste) >= 2
    modus = "mc" if ist_mc else "frei"

    return {
        "_gewaehlt": False,
        "id": f.get("id"),
        "frage": f.get("frage", ""),
        "antwort": f.get("antwort", ""),
        "kategorie": f.get("kategorie"),
        "schwierigkeit": f.get("schwierigkeit"),
        "modus": modus,
        "antworten_mc": mc_liste if mc_liste else None,
        "richtige_antwort_index": richtig_idx,
        "bild_url": f.get("bild_url"),
        "audio_url": f.get("audio_url"),
        "video_url": f.get("video_url"),
    }

def _speichere_fragen_lokal(roh):
    fragen = [_konvertiere_frage(f) for f in roh]
    config = lese_oder_erstelle_config()
    config["fragen"] = fragen
    with open(KONFIG, "w", encoding="utf-8") as fh:
        json.dump(config, fh, ensure_ascii=False, indent=2)
    return fragen
spiel_prozess = None

# ── MEME-BOARD ──
STANDARD_MEME_BOARD = {"kacheln": [
    {"id":"applaus",       "name":"Applaus",         "icon":"👏","kategorie":"reaktion","typ":"sound","sound":None},
    {"id":"trommelwirbel", "name":"Trommelwirbel",   "icon":"🥁","kategorie":"spannung","typ":"sound","sound":None},
    {"id":"lacher",        "name":"Lacher",          "icon":"😂","kategorie":"reaktion","typ":"sound","sound":None},
    {"id":"fail",          "name":"Fail-Sound",      "icon":"💥","kategorie":"ergebnis","typ":"sound","sound":None},
    {"id":"falsch",        "name":"Falsche Antwort", "icon":"❌","kategorie":"ergebnis","typ":"sound","sound":None},
    {"id":"signal",        "name":"Signalton",       "icon":"🔔","kategorie":"spannung","typ":"sound","sound":None},
    {"id":"ticktack",      "name":"Tick-Tack",       "icon":"⏳","kategorie":"spannung","typ":"sound","sound":None},
    {"id":"fanfare",       "name":"Fanfare",         "icon":"🎺","kategorie":"ergebnis","typ":"gif","sound":None,"gif":None},
    {"id":"konfetti",      "name":"Konfetti-Sieg",   "icon":"🎉","kategorie":"ergebnis","typ":"gif","sound":None,"gif":None},
]}

def lade_meme_board():
    if not os.path.exists(MEME_KONFIG):
        with open(MEME_KONFIG, "w", encoding="utf-8") as f:
            json.dump(STANDARD_MEME_BOARD, f, ensure_ascii=False, indent=2)
        return STANDARD_MEME_BOARD
    with open(MEME_KONFIG, "r", encoding="utf-8") as f:
        return json.load(f)

ADMIN_ROLLEN_DATEI = os.path.join(BASIS, "admin_rollen.json")

def _lade_umgebungs_key(name):
    """Liest einen Schlüssel aus Umgebungsvariable oder .env-Datei im Projektordner."""
    key = os.environ.get(name, "")
    if not key:
        env_pfad = os.path.join(BASIS, ".env")
        try:
            with open(env_pfad, encoding="utf-8") as f:
                for zeile in f:
                    zeile = zeile.strip()
                    if zeile.startswith(f"{name}="):
                        key = zeile.split("=", 1)[1].strip()
                        break
        except FileNotFoundError:
            pass
    return key

def giphy_api_key():
    key = _lade_umgebungs_key("GIPHY_API_KEY")
    if not key and os.path.exists(KONFIG):
        with open(KONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        key = (cfg.get("einstellungen") or {}).get("giphy_api_key", "")
    return key

def freesound_api_key():
    return _lade_umgebungs_key("FREESOUND_API_KEY")

def lese_admin_emails():
    admins = set()
    env_admins = _lade_umgebungs_key("ADMIN_EMAILS")
    if env_admins:
        admins.update(e.strip().lower() for e in env_admins.split(",") if e.strip())
    if os.path.exists(ADMIN_ROLLEN_DATEI):
        try:
            with open(ADMIN_ROLLEN_DATEI, "r", encoding="utf-8") as f:
                d = json.load(f)
            admins.update(e.lower() for e in d.get("admins", []))
        except Exception:
            pass
    return admins

def ist_admin(email):
    return bool(email) and email.lower() in lese_admin_emails()

def schreibe_admin_emails(emails):
    with open(ADMIN_ROLLEN_DATEI, "w", encoding="utf-8") as f:
        json.dump({"admins": sorted(e.lower() for e in emails)}, f, ensure_ascii=False, indent=2)

def check_admin():
    cfg = lese_cloud_config()
    if not ist_admin(cfg.get("email", "")):
        return jsonify({"error": "Zugriff verweigert – keine Adminrechte"}), 403
    return None

_popup_timer = None   # server-side 3s timer for buzzer popup
_popup_aktiv = False  # True while popup should be visible; False after timer fired

spiel_state = {
    "modus": "warten",
    "aktuelle_frage": None,
    "frage_idx": 0,
    "warteschlange": [],
    "punkte": {},
    "spielmodus": "frei",
    "mc_gewaehlt": None,
    "punktestand_sichtbar": False
}

# Letzter Buzzer-Druck pro Spieler-Nr  { nr: unix_timestamp }
buzzer_zuletzt = {}

# Verbundene Buzzer-Geräte { nr: {sid, rssi, laedt, voll, version, zuletzt, online} }
buzzer_geraete = {}
sid_zu_nr = {}  # SID → Buzzer-Nr (für Disconnect-Tracking)

# ── CLOUD-CONFIG HELPERS ──
def lese_cloud_config():
    try:
        with open(CLOUD_KONFIG, "r") as f:
            return json.load(f)
    except Exception:
        return {}

def schreibe_cloud_config(cfg):
    with open(CLOUD_KONFIG, "w") as f:
        json.dump(cfg, f, indent=2)

def lese_oder_erstelle_config():
    """Liest quiz_config.json, erstellt sie mit Standardwerten falls nicht vorhanden."""
    if os.path.exists(KONFIG):
        with open(KONFIG, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"einstellungen": {}, "spieler": [], "fragen": []}

def cloud_request(methode, url, token=None, daten=None, timeout=15):
    """Hilfsfunktion für HTTP-Requests zum Cloud-Server."""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(daten).encode() if daten else None
    req = urllib.request.Request(url, data=body, headers=headers, method=methode)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())

def schreibe_state(modus):
    with open(STATE_DATEI, "w") as f: f.write(modus)

def lese_state():
    try:
        with open(STATE_DATEI, "r") as f: return f.read().strip()
    except: return "warten"

def spiel_laeuft():
    return spiel_prozess is not None and spiel_prozess.poll() is None

BUZZER_LOG = os.path.join(BASIS, "quiz_buzzer.log")

def starte_quiz():
    global spiel_prozess
    env = {**os.environ, "DISPLAY": ":0"}
    if spiel_laeuft():
        # quiz_buzzer.py läuft noch im Beamer-Modus → aufwecken
        try:
            spiel_prozess.send_signal(signal.SIGUSR2)
        except Exception as e:
            print(f"starte_quiz SIGUSR2 Fehler: {e}")
    else:
        log = open(BUZZER_LOG, "w")
        spiel_prozess = subprocess.Popen(
            [sys.executable, os.path.join(BASIS, "quiz_buzzer.py")],
            env=env,
            stdout=log,
            stderr=log
        )
    schreibe_state("warten")

def stoppe_pygame():
    """Schickt quiz_buzzer.py in den Beamer-Modus (zeigt Schwarz, bleibt am Leben).
    So bleibt SDL aktiv und die X11-Displayauflösung korrekt."""
    if spiel_laeuft():
        try:
            spiel_prozess.send_signal(signal.SIGUSR1)
        except Exception as e:
            print(f"stoppe_pygame SIGUSR1 Fehler: {e}")

# ── ROUTES ──
@app.route("/")
def index():
    # WLAN noch nicht eingerichtet? → Setup-Assistent (einmalig)
    if not os.path.exists(SETUP_DATEI):
        return redirect("/setup")
    # Sonst: bei jedem Boot zur Anmelde-/Modusauswahl
    return redirect("/login")

@app.route("/setup")
def setup_page():
    return send_from_directory(BASIS, "setup.html")

@app.route("/login")
def login_page():
    return send_from_directory(BASIS, "login.html")

# ══════════════════════════════════════════════════════════════════════════════
# SETUP-ASSISTENT ROUTEN
# ══════════════════════════════════════════════════════════════════════════════

def _get_ip():
    try:
        return subprocess.check_output("hostname -I", shell=True).decode().strip().split()[0]
    except Exception:
        return None

def _get_wlan_ssid():
    try:
        return subprocess.check_output("iwgetid -r", shell=True).decode().strip()
    except Exception:
        return None

@app.route("/api/setup/status")
def setup_status():
    ip   = _get_ip()
    ssid = _get_wlan_ssid()
    cfg  = lese_cloud_config()
    return jsonify({
        "wlan":  {"verbunden": bool(ip), "ssid": ssid or "", "ip": ip or ""},
        "cloud": {"modus": cfg.get("modus",""), "name": cfg.get("benutzer_name",""), "email": cfg.get("email","")},
        "setup_fertig": os.path.exists(SETUP_DATEI),
    })

@app.route("/api/setup/ip")
def setup_ip():
    ip   = _get_ip()
    ssid = _get_wlan_ssid()
    return jsonify({"ip": ip or "", "ssid": ssid or "", "url": f"http://{ip}:5000" if ip else ""})

@app.route("/api/setup/wlan/scan")
def setup_wlan_scan():
    try:
        subprocess.run(["nmcli", "device", "wifi", "rescan"], timeout=5, capture_output=True)
        import time; time.sleep(2)
        out = subprocess.check_output(
            ["nmcli", "--terse", "--fields", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"],
            timeout=10
        ).decode("utf-8", errors="replace")
        netzwerke, seen = [], set()
        for line in out.strip().splitlines():
            # rsplit von rechts: SIGNAL und SECURITY enthalten keine Doppelpunkte
            parts = line.rsplit(":", 2)
            if len(parts) < 2:
                continue
            ssid = parts[0].replace("\\:", ":").strip()
            if not ssid or ssid == "--" or ssid in seen:
                continue
            seen.add(ssid)
            try:    signal = int(parts[1])
            except Exception: signal = 0
            secured = len(parts) > 2 and "--" not in parts[2] and parts[2].strip() != ""
            netzwerke.append({"ssid": ssid, "signal": signal, "secured": secured})
        netzwerke.sort(key=lambda x: x["signal"], reverse=True)
        return jsonify(netzwerke)
    except FileNotFoundError:
        return jsonify({"error": "nmcli nicht gefunden – WLAN-Verwaltung nicht verfügbar"}), 503
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/setup/wlan/verbinden", methods=["POST"])
def setup_wlan_verbinden():
    d       = request.get_json() or {}
    ssid    = d.get("ssid", "").strip()
    passwort = d.get("passwort", "").strip()
    if not ssid:
        return jsonify({"error": "SSID fehlt"}), 400
    try:
        cmd = ["nmcli", "device", "wifi", "connect", ssid]
        if passwort:
            cmd += ["password", passwort]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            import time; time.sleep(1)
            return jsonify({"status": "ok", "ip": _get_ip() or ""})
        err = (r.stderr or r.stdout).strip()
        return jsonify({"error": err or "Verbindung fehlgeschlagen"}), 400
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Zeitüberschreitung – Verbindung fehlgeschlagen"}), 408
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/setup/qr")
def setup_qr():
    """QR-Code als SVG.
    ?phone=1  → URL zeigt auf /setup?mode=phone  (für TV-Bildschirm)
    sonst     → URL zeigt auf Geräte-Startseite  (für Moderator-Verbindung)
    """
    try:
        import qrcode, qrcode.image.svg, io
        ip   = _get_ip() or "schlagfertig.local"
        base = f"http://{ip}:5000"
        if request.args.get("phone") == "1":
            url = base + "/setup?mode=phone"
        else:
            url = base
        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        return Response(buf.getvalue(), mimetype="image/svg+xml")
    except ImportError:
        return Response("", status=503)   # Fallback: JS zeigt URL-Text
    except Exception:
        return Response("", status=500)

@app.route("/api/setup/abschliessen", methods=["POST"])
def setup_abschliessen():
    with open(SETUP_DATEI, "w") as f:
        f.write("fertig")
    return jsonify({"status": "ok"})

@app.route("/display")
def display_page():
    return redirect('/game', code=301)

@app.route("/qr")
def qr_seite():
    return send_from_directory(BASIS, "qr_bild.html")

@app.route("/game")
def game_page():
    import time as _t
    v = request.args.get('v')
    if not v:
        return redirect(f'/game?v={int(_t.time())}', code=302)
    resp = send_from_directory(BASIS, "game.html")
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '-1'
    return resp

@app.route("/moderator")
def moderator_page():
    return send_from_directory(BASIS, "moderator.html")

@app.route("/sio.js")
def sio_js():
    """Socket.IO client JS – lokal gecacht, einmal vom CDN geholt."""
    ziel = os.path.join(BASIS, "socket.io.min.js")
    if not os.path.exists(ziel):
        # Einmalig herunterladen und cachen
        try:
            cdn = "https://cdnjs.cloudflare.com/ajax/libs/socket.io/4.7.2/socket.io.min.js"
            req = urllib.request.Request(cdn, headers={"User-Agent": "Schlagfertig/1.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                with open(ziel, "wb") as f:
                    f.write(r.read())
        except Exception:
            from flask import redirect
            return redirect("https://cdnjs.cloudflare.com/ajax/libs/socket.io/4.7.2/socket.io.min.js")
    return send_from_directory(BASIS, "socket.io.min.js",
                               mimetype="application/javascript",
                               max_age=604800)

@app.route("/spielmodus")
def spielmodus_page():
    return send_from_directory(BASIS, "spielmodus.html")

@app.route("/editor")
def editor(): return send_from_directory(BASIS, "quiz_editor.html")

@app.route("/api/config", methods=["GET"])
def get_config():
    if not os.path.exists(KONFIG):
        return jsonify({"error": "Keine Konfiguration"}), 404
    with open(KONFIG, "r", encoding="utf-8") as f:
        return jsonify(json.load(f))

@app.route("/api/config", methods=["POST"])
def save_config():
    try:
        data = request.get_json()
        with open(KONFIG, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/spiel/starten", methods=["POST"])
def spiel_starten():
    global spiel_prozess
    try:
        if not spiel_laeuft():
            starte_quiz()
        schreibe_state("warten")
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/spiel/stoppen", methods=["POST"])
def spiel_stoppen():
    global spiel_prozess
    try:
        schreibe_state("stoppen")
        if spiel_laeuft():
            # quiz_buzzer.py am Leben lassen – SDL bleibt aktiv, Auflösung bleibt korrekt.
            # Nur aus Beamer-Modus aufwecken, falls 100leute gerade lief.
            try:
                spiel_prozess.send_signal(signal.SIGUSR2)
            except Exception:
                pass
        else:
            starte_quiz()
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/spiel/status")
def spiel_status():
    return jsonify({"laeuft": spiel_laeuft(), "state": lese_state()})

@app.route("/api/buzzer/status")
def buzzer_status():
    """Gibt zurück wann jeder Buzzer zuletzt gedrückt wurde."""
    import time as _time
    now = _time.time()
    return jsonify({
        "buzzer": {str(nr): {"ts": ts, "vor_sek": round(now - ts, 1)}
                   for nr, ts in buzzer_zuletzt.items()},
        "gesamt": len(buzzer_zuletzt),
    })

@app.route("/api/buzzer/reset", methods=["POST"])
def buzzer_reset():
    """Setzt Buzzer-Status zurück (Testmodus neu starten)."""
    buzzer_zuletzt.clear()
    socketio.emit('buzzer_status_reset')
    return jsonify({"status": "ok"})

# ══════════════════════════════════════════════════════════════════════════════
# CLOUD-SYNC ROUTEN
# ══════════════════════════════════════════════════════════════════════════════

@app.route("/api/cloud/config", methods=["GET"])
def cloud_config_get():
    cfg = lese_cloud_config()
    anzahl = 0
    try:
        with open(KONFIG, encoding="utf-8") as f:
            qcfg = json.load(f)
            anzahl = len(qcfg.get("fragen", []))
    except Exception:
        pass
    return jsonify({
        "cloud_url":  cfg.get("cloud_url", ""),
        "name":       cfg.get("benutzer_name", ""),
        "email":      cfg.get("email", ""),
        "modus":      cfg.get("modus", ""),
        "anzahl":     anzahl,
        "rolle":      "admin" if ist_admin(cfg.get("email","")) else "user",
    })

def lade_supabase_fragen(url=None):
    """Lädt Fragen vom öffentlichen Supabase-Bucket und konvertiert ins lokale Format."""
    ziel = url or SUPABASE_SYNC
    req  = urllib.request.Request(ziel, headers={"User-Agent": "Schlagfertig/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = json.loads(r.read().decode())
    roh = raw if isinstance(raw, list) else raw.get("fragen", raw.get("data", []))
    fragen = []
    for f in roh:
        fragen.append({
            "_gewaehlt":              False,
            "id":                     f.get("id"),
            "frage":                  f.get("frage", ""),
            "antwort":                f.get("antwort", ""),
            "kategorie":              f.get("kategorie"),
            "schwierigkeit":          f.get("schwierigkeit"),
            "modus":                  f.get("modus", "frei"),
            "antworten_mc":           f.get("antworten_mc"),
            "richtige_antwort_index": f.get("richtige_antwort_index"),
            "bild_url":               f.get("bild_url"),
            "audio_url":              f.get("audio_url"),
            "video_url":              f.get("video_url"),
        })
    return fragen

@app.route("/api/cloud/sync", methods=["POST"])
def cloud_sync():
    """Konto-Login und personalisierte Fragen laden (Supabase-Auth – kommt bald)."""
    # TODO: Supabase User-Auth implementieren wenn Accounts aktiv sind.
    # Bis dahin: gleicher Ablauf wie Gastmodus (öffentliche Bibliothek).
    try:
        fragen = lade_supabase_fragen()
        config = lese_oder_erstelle_config()
        config["fragen"] = fragen
        with open(KONFIG, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        schreibe_cloud_config({"modus": "gast"})
        threading.Thread(target=_sync_100leute_stille, daemon=True).start()
        return jsonify({"status": "ok", "name": "Gast", "anzahl": len(fragen)})
    except urllib.error.URLError as e:
        return jsonify({"error": f"Supabase nicht erreichbar: {e.reason}"}), 503
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/cloud/sync-refresh", methods=["POST"])
def cloud_sync_refresh():
    """Fragen erneut von Supabase laden."""
    try:
        fragen = lade_supabase_fragen()
        config = lese_oder_erstelle_config()
        config["fragen"] = fragen
        threading.Thread(target=_sync_100leute_stille, daemon=True).start()
        with open(KONFIG, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        return jsonify({"status": "ok", "anzahl": len(fragen)})
    except urllib.error.URLError as e:
        return jsonify({"error": f"Supabase nicht erreichbar: {e.reason}"}), 503
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/cloud/gast", methods=["POST"])
def cloud_gast():
    """Gastmodus: Fragen von Supabase laden, kein Account nötig."""
    try:
        fragen = lade_supabase_fragen()
        config = lese_oder_erstelle_config()
        config["fragen"] = fragen
        threading.Thread(target=_sync_100leute_stille, daemon=True).start()
        with open(KONFIG, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        schreibe_cloud_config({"modus": "gast"})
        return jsonify({"status": "ok", "anzahl": len(fragen)})
    except urllib.error.URLError:
        # Kein Internet: lokale Fragen nutzen (Fallback)
        schreibe_cloud_config({"modus": "gast"})
        return jsonify({"status": "ok", "anzahl": 0, "offline": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/cloud/abmelden", methods=["POST"])
def cloud_abmelden():
    """Cloud-Konto vom Gerät abmelden."""
    schreibe_cloud_config({})
    return jsonify({"status": "ok"})

@app.route("/api/cloud/login", methods=["POST"])
def cloud_login():
    """Supabase-Login mit E-Mail + Passwort – lädt Fragen des Benutzers."""
    if not SUPABASE_ANON_KEY:
        return jsonify({"error": "SUPABASE_ANON_KEY nicht gesetzt (siehe /etc/environment auf dem Pi)"}), 503
    d        = request.get_json() or {}
    email    = d.get("email", "").strip()
    passwort = d.get("passwort", "")
    if not email or not passwort:
        return jsonify({"error": "E-Mail und Passwort erforderlich"}), 400
    try:
        sess  = _sb_auth(email, passwort)
        at    = sess["access_token"]
        rt    = sess.get("refresh_token", "")
        user  = sess.get("user", {})
        name  = (user.get("user_metadata") or {}).get("name") or email.split("@")[0]
        roh   = _sb_fragen(at)
        fragen = _speichere_fragen_lokal(roh)
        rolle = "admin" if ist_admin(email) else "user"
        schreibe_cloud_config({
            "modus": "konto", "email": email,
            "benutzer_name": name, "user_id": user.get("id", ""),
            "access_token": at, "refresh_token": rt, "rolle": rolle,
        })
        threading.Thread(target=_sync_100leute_stille, daemon=True).start()
        return jsonify({"status": "ok", "name": name, "anzahl": len(fragen), "rolle": rolle})
    except urllib.error.HTTPError as e:
        if e.code == 400:
            return jsonify({"error": "E-Mail oder Passwort falsch"}), 401
        return jsonify({"error": f"Supabase-Fehler {e.code}"}), e.code
    except urllib.error.URLError:
        return jsonify({"error": "Supabase nicht erreichbar – WLAN prüfen"}), 503
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/cloud/auto-refresh", methods=["POST"])
def cloud_auto_refresh():
    """Erneuert Token und lädt Fragen neu – für automatischen Login nach Neustart."""
    cfg = lese_cloud_config()
    if cfg.get("modus") != "konto":
        return jsonify({"error": "Kein gespeichertes Konto"}), 400
    at  = cfg.get("access_token", "")
    rt  = cfg.get("refresh_token", "")
    name  = cfg.get("benutzer_name", "")
    email = cfg.get("email", "")
    # Erst mit bestehendem Token versuchen
    try:
        roh    = _sb_fragen(at)
        fragen = _speichere_fragen_lokal(roh)
        threading.Thread(target=_sync_100leute_stille, daemon=True).start()
        return jsonify({"status": "ok", "name": name, "email": email, "anzahl": len(fragen),
                        "rolle": "admin" if ist_admin(email) else "user"})
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403) or not rt:
            return jsonify({"error": f"Fehler {e.code}"}), e.code
    # Token abgelaufen → erneuern
    try:
        sess    = _sb_refresh(rt)
        new_at  = sess["access_token"]
        new_rt  = sess.get("refresh_token", rt)
        roh     = _sb_fragen(new_at)
        fragen  = _speichere_fragen_lokal(roh)
        cfg["access_token"]  = new_at
        cfg["refresh_token"] = new_rt
        cfg["rolle"] = "admin" if ist_admin(email) else "user"
        schreibe_cloud_config(cfg)
        threading.Thread(target=_sync_100leute_stille, daemon=True).start()
        return jsonify({"status": "ok", "name": name, "email": email, "anzahl": len(fragen),
                        "rolle": cfg["rolle"]})
    except Exception as e:
        return jsonify({"error": str(e)}), 401

@app.route("/api/csv-upload", methods=["POST"])
def csv_upload():
    try:
        if "file" not in request.files:
            return jsonify({"error": "Keine Datei"}), 400
        file = request.files["file"]
        spielmodus = request.args.get("spielmodus", "frei")
        # Verschiedene Encodings versuchen
        raw = file.read()
        content = None
        for encoding in ['utf-8-sig', 'utf-8', 'cp1252', 'latin-1', 'iso-8859-1']:
            try:
                content = raw.decode(encoding)
                break
            except:
                continue
        if content is None:
            return jsonify({"error": "Datei konnte nicht gelesen werden – bitte als UTF-8 speichern"}), 400
        reader = csv.DictReader(io.StringIO(content))
        fragen, fehler = [], []
        for i, row in enumerate(reader, start=2):
            frage   = row.get("frage","").strip()
            antwort = row.get("antwort","").strip()
            if not frage or not antwort:
                fehler.append(f"Zeile {i}: fehlt"); continue
            kat  = row.get("kategorie","Allgemein").strip()
            schw = row.get("schwierigkeit","leicht").strip().lower()
            if schw not in ["leicht","mittel","schwer"]: schw="leicht"
            mc_a = row.get("antwort_a","").strip()
            mc_b = row.get("antwort_b","").strip()
            mc_c = row.get("antwort_c","").strip()
            mc_d = row.get("antwort_d","").strip()
            richtig = row.get("richtige_antwort","").strip().upper()
            fo = {"frage":frage,"antwort":antwort,"kategorie":kat,"schwierigkeit":schw,"modus":spielmodus,"basis":False}
            if mc_a and mc_b and mc_c and mc_d:
                fo["antworten_mc"] = [mc_a,mc_b,mc_c,mc_d]
                fo["richtige_antwort_index"] = {"A":0,"B":1,"C":2,"D":3}.get(richtig,0)
                fo["modus"] = "mc"
            fragen.append(fo)
        if not fragen:
            return jsonify({"error":"Keine gültigen Fragen gefunden","fehler":fehler}), 400
        config = json.load(open(KONFIG,"r",encoding="utf-8")) if os.path.exists(KONFIG) else {"einstellungen":{},"spieler":[],"fragen":[]}
        if request.args.get("modus") == "hinzufuegen":
            config["fragen"].extend(fragen)
        else:
            config["fragen"] = fragen
        json.dump(config, open(KONFIG,"w",encoding="utf-8"), ensure_ascii=False, indent=2)
        return jsonify({"status":"ok","anzahl":len(fragen),"fehler":fehler})
    except Exception as e:
        return jsonify({"error":str(e)}), 500

@app.route("/api/csv-vorlage")
def csv_vorlage():
    v  = "frage,antwort,kategorie,schwierigkeit,antwort_a,antwort_b,antwort_c,antwort_d,richtige_antwort\n"
    v += "Was ist die Hauptstadt von Frankreich?,Paris,Geografie,leicht,Berlin,Paris,Madrid,Rom,B\n"
    v += "Wie viele Planeten hat unser Sonnensystem?,8,Astronomie,leicht,,,,,\n"
    v += "Wer hat euch verkuppelt?,Max Mustermann,Hochzeit,leicht,,,,,\n"
    return Response(v, mimetype="text/csv",
                    headers={"Content-Disposition":"attachment; filename=schlagfertig_vorlage.csv"})

def _punkte_zu_nr(punkte_roh):
    """Wandelt name-basierte Punkte ({"Max": 10}) in nr-basierte ({"1": 10}) um."""
    aktive = spiel_state.get('aktive_spieler', [])
    name_zu_nr = {s['name']: str(s['nr']) for s in aktive if 'name' in s and 'nr' in s}
    if not name_zu_nr:
        return punkte_roh
    konv = {}
    for k, v in punkte_roh.items():
        konv[name_zu_nr.get(str(k), str(k))] = v
    return konv

# ── WEBSOCKET EVENTS ──
@socketio.on('connect')
def on_connect():
    print(f"[SIO] Client verbunden: {request.sid}")
    emit('state_update', spiel_state)
    if not _popup_aktiv:
        emit('buzzer_popup_ausblenden')

@socketio.on('disconnect')
def on_disconnect():
    sid = request.sid
    print(f"[SIO] Client getrennt: {sid}")
    nr = sid_zu_nr.pop(sid, None)
    if nr is not None and buzzer_geraete.get(nr, {}).get('sid') == sid:
        buzzer_geraete[nr]['online'] = False
        socketio.emit('admin_buzzer_update', buzzer_geraete[nr])

@socketio.on('buzzer_ping')
def on_buzzer_ping(data):
    import time as _time
    nr = data.get('nr')
    if nr is None:
        return
    sid = request.sid
    sid_zu_nr[sid] = nr
    buzzer_geraete[nr] = {
        'nr':      nr,
        'sid':     sid,
        'rssi':    data.get('rssi', 0),
        'laedt':   data.get('laedt', False),
        'voll':    data.get('voll', False),
        'version': data.get('version', '?'),
        'zuletzt': _time.time(),
        'online':  True,
    }
    socketio.emit('admin_buzzer_update', buzzer_geraete[nr])

@socketio.on('admin_test_buzzer')
def on_admin_test_buzzer(data):
    nr = data.get('nr')
    if nr is not None and nr in buzzer_geraete and buzzer_geraete[nr].get('online'):
        sid = buzzer_geraete[nr]['sid']
        socketio.emit('test_buzzer', {'nr': nr}, to=sid)

@socketio.on('admin_ota_start')
def on_admin_ota_start(data):
    nr = data.get('nr')  # None = alle
    try:
        server_ip = socket.gethostbyname(socket.gethostname())
    except Exception:
        server_ip = '127.0.0.1'
    url = f'http://{server_ip}:5000/api/firmware/latest.bin'
    if nr is not None:
        info = buzzer_geraete.get(nr)
        if info and info.get('online') and info.get('sid'):
            socketio.emit('ota_start', {'url': url}, to=info['sid'])
    else:
        for info in buzzer_geraete.values():
            if info.get('online') and info.get('sid'):
                socketio.emit('ota_start', {'url': url}, to=info['sid'])

@socketio.on('mod_starten')
def on_mod_starten(data):
    spiel_state['modus'] = 'spiel'
    spiel_state['frage_idx'] = 0
    spiel_state['aktuelle_frage'] = data.get('frage')
    spiel_state['warteschlange'] = []
    spiel_state['aktive_spieler'] = data.get('aktive_spieler', [])
    spiel_state['punkte'] = _punkte_zu_nr(data.get('punkte', {}))
    spiel_state['spielmodus'] = data.get('spielmodus', 'frei')
    spiel_state['punktestand_sichtbar'] = False
    spiel_state['zeitlimit_aktiv'] = data.get('zeitlimit_aktiv', False)
    spiel_state['zeitlimit_sek'] = data.get('zeitlimit_sek', 30)
    schreibe_state("spiel")
    socketio.emit('state_update', spiel_state)
    socketio.emit('zeige_frage', {
        'frage': spiel_state['aktuelle_frage'],
        'idx': 0,
        'gesamt': data.get('gesamt', 1),
        'spielmodus': spiel_state['spielmodus'],
        'aktive_spieler': spiel_state['aktive_spieler'],
        'zeitlimit_aktiv': spiel_state['zeitlimit_aktiv'],
        'zeitlimit_sek': spiel_state['zeitlimit_sek']
    })

@socketio.on('mod_naechste_frage')
def on_naechste_frage(data):
    spiel_state['aktuelle_frage'] = data.get('frage')
    spiel_state['frage_idx'] = data.get('idx', 0)
    spiel_state['warteschlange'] = []
    spiel_state['mc_gewaehlt'] = None
    _cancel_popup_timer()
    if data.get('aktive_spieler'):
        spiel_state['aktive_spieler'] = data.get('aktive_spieler')
    spiel_state['zeitlimit_aktiv'] = data.get('zeitlimit_aktiv', spiel_state.get('zeitlimit_aktiv', False))
    spiel_state['zeitlimit_sek'] = data.get('zeitlimit_sek', spiel_state.get('zeitlimit_sek', 30))
    socketio.emit('state_update', spiel_state)
    socketio.emit('zeige_frage', {
        'frage': spiel_state['aktuelle_frage'],
        'idx': spiel_state['frage_idx'],
        'gesamt': data.get('gesamt', 1),
        'spielmodus': data.get('spielmodus', 'frei'),
        'aktive_spieler': spiel_state.get('aktive_spieler', []),
        'zeitlimit_aktiv': spiel_state['zeitlimit_aktiv'],
        'zeitlimit_sek': spiel_state['zeitlimit_sek']
    })

@socketio.on('mod_richtig')
def on_richtig(data):
    spiel_state['punkte'] = _punkte_zu_nr(data.get('punkte', {}))
    spiel_state['warteschlange'] = []
    _cancel_popup_timer()
    socketio.emit('state_update', spiel_state)
    socketio.emit('zeige_ergebnis', {'richtig': True, 'delta': data.get('delta', 10)})

@socketio.on('mod_falsch')
def on_falsch(data):
    spiel_state['punkte'] = _punkte_zu_nr(data.get('punkte', {}))
    if spiel_state['warteschlange']:
        spiel_state['warteschlange'].pop(0)
    _cancel_popup_timer()
    # Nächsten Spieler in der Warteschlange anzeigen
    if spiel_state['warteschlange']:
        _starte_popup_timer()
    socketio.emit('state_update', spiel_state)
    socketio.emit('zeige_ergebnis', {
        'richtig': False,
        'delta': data.get('delta', 5),
        'punkte': spiel_state['punkte'],
        'warteschlange': spiel_state['warteschlange']
    })

@socketio.on('mod_mc_auswahl')
def on_mc_auswahl(data):
    spiel_state['mc_gewaehlt'] = data.get('idx')
    socketio.emit('zeige_mc_auswahl', {
        'idx': data.get('idx'),
        'antwort': data.get('antwort')
    })

@socketio.on('mod_mc_aufloesen')
def on_mc_aufloesen(data):
    spiel_state['punkte'] = _punkte_zu_nr(data.get('punkte', {}))
    richtig = data.get('richtig', False)
    if richtig:
        spiel_state['warteschlange'] = []
        _cancel_popup_timer()
    else:
        if spiel_state['warteschlange']:
            spiel_state['warteschlange'].pop(0)
        _cancel_popup_timer()
        if spiel_state['warteschlange']:
            _starte_popup_timer()
    socketio.emit('state_update', spiel_state)
    socketio.emit('zeige_mc_aufloesen', {
        'gewaehlt': data.get('gewaehlt'),
        'richtig_idx': data.get('richtig_idx'),
        'falsch_idx': data.get('falsch_idx'),
        'richtig': richtig,
        'delta': data.get('delta', 10),
        'punkte': spiel_state['punkte'],
        'warteschlange': spiel_state['warteschlange']
    })

@socketio.on('mod_freigeben')
def on_freigeben():
    spiel_state['warteschlange'] = []
    _cancel_popup_timer()
    socketio.emit('state_update', spiel_state)
    socketio.emit('buzzer_freigeben')

@socketio.on('mod_meme')
def on_mod_meme(data):
    gif = data.get('gif')
    if not gif:
        return
    payload = {'gif': gif}
    socketio.emit('zeige_meme', payload)
    socketio.emit('zeige_meme', payload, namespace='/100leute')

@socketio.on('mod_toggle_punktestand')
def on_toggle_punktestand(data):
    spiel_state['punktestand_sichtbar'] = not spiel_state.get('punktestand_sichtbar', False)
    socketio.emit('zeige_punktestand', {
        'sichtbar': spiel_state['punktestand_sichtbar'],
        'punkte': _punkte_zu_nr(data.get('punkte', {})),
        'spieler': data.get('spieler', [])
    })

@socketio.on('mod_sieger')
def on_sieger(data):
    spiel_state['modus'] = 'sieger'
    socketio.emit('zeige_sieger', {
        'punkte': _punkte_zu_nr(data.get('punkte', {})),
        'spieler': data.get('spieler', [])
    })

@socketio.on('mod_stoppen')
def on_stoppen():
    spiel_state['modus'] = 'warten'
    spiel_state['warteschlange'] = []
    _cancel_popup_timer()
    schreibe_state("stoppen")
    socketio.emit('state_update', spiel_state)

def _starte_popup_timer():
    global _popup_timer, _popup_aktiv
    if _popup_timer is not None:
        _popup_timer.cancel()
    _popup_aktiv = True
    def _timer_callback():
        global _popup_aktiv
        _popup_aktiv = False
        socketio.emit('buzzer_popup_ausblenden')
    _popup_timer = threading.Timer(3.0, _timer_callback)
    _popup_timer.daemon = True
    _popup_timer.start()

def _cancel_popup_timer():
    global _popup_timer, _popup_aktiv
    if _popup_timer is not None:
        _popup_timer.cancel()
        _popup_timer = None
    _popup_aktiv = False
    socketio.emit('buzzer_popup_ausblenden')

@socketio.on('buzzer_gedrueckt')
def on_buzzer(data):
    import time as _time
    print(f"[BUZZER] buzzer_gedrueckt empfangen: {data}")
    nr = data.get('nr')
    eintrag = {'nr': nr, 'ms': data.get('ms')}
    neu = not any(e['nr'] == eintrag['nr'] for e in spiel_state['warteschlange'])
    if neu:
        spiel_state['warteschlange'].append(eintrag)
    # Letzten Druckzeitpunkt speichern (für Buzzer-Status)
    if nr is not None:
        buzzer_zuletzt[nr] = _time.time()
        socketio.emit('buzzer_status_update', {'nr': nr, 'ts': buzzer_zuletzt[nr]})
        # Admin-Karte aktualisieren (zeigt letzten Buzz)
        if nr in buzzer_geraete:
            buzzer_geraete[nr]['zuletzt_gedrückt'] = buzzer_zuletzt[nr]
            socketio.emit('admin_buzzer_update', buzzer_geraete[nr])
    # state_update NUR an Browser-Clients (ESP32-SIDs überspringen)
    esp_sids = list(sid_zu_nr.keys())
    socketio.emit('state_update', spiel_state, skip_sid=esp_sids if esp_sids else None)
    # Popup nur für den ersten Spieler in der Warteschlange anzeigen
    if neu and len(spiel_state['warteschlange']) == 1:
        _starte_popup_timer()

@socketio.on('test_start')
def on_test_start():
    """Browser öffnet Buzzer-Tab → Test-Modus an quiz_buzzer.py weiterleiten."""
    socketio.emit('test_start')

@socketio.on('test_stop')
def on_test_stop():
    """Browser verlässt Buzzer-Tab → Test-Modus beenden."""
    socketio.emit('test_stop')

@socketio.on('buzzer_test_press')
def on_buzzer_test_press(data):
    """Empfängt rohen Buzzer-Druck im Testmodus und leitet ihn an Clients weiter."""
    nr = data.get('nr')
    if nr is not None:
        import time as _time
        buzzer_zuletzt[nr] = _time.time()
        socketio.emit('buzzer_status_update', {'nr': nr, 'ts': buzzer_zuletzt[nr]})

@socketio.on('buzzer_test_release')
def on_buzzer_test_release(data):
    """Buzzer wurde losgelassen im Testmodus."""
    nr = data.get('nr')
    if nr is not None:
        buzzer_zuletzt.pop(nr, None)
        socketio.emit('buzzer_status_clear', {'nr': nr})

@socketio.on('buzzer_reset_test')
def on_buzzer_reset_test():
    """Setzt alle Buzzer-Zeitstempel zurück (für Testmodus)."""
    buzzer_zuletzt.clear()
    socketio.emit('buzzer_status_reset')

@app.route("/sounds/<dateiname>")
def serve_sound(dateiname):
    return send_from_directory(BASIS, dateiname)

@app.route("/api/sound-upload", methods=["POST"])
def sound_upload():
    try:
        if "file" not in request.files:
            return jsonify({"error": "Keine Datei"}), 400
        file = request.files["file"]
        if not file.filename.endswith(('.mp3', '.wav', '.ogg')):
            return jsonify({"error": "Nur MP3, WAV oder OGG erlaubt"}), 400
        # Datei speichern
        ziel = os.path.join(BASIS, file.filename)
        file.save(ziel)
        return jsonify({"status": "ok", "dateiname": file.filename})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/meme-sounds/<dateiname>")
def serve_meme_sound(dateiname):
    return send_from_directory(SOUNDS_DIR, dateiname)

@app.route("/gifs/<dateiname>")
def serve_gif(dateiname):
    return send_from_directory(GIFS_DIR, dateiname)

@app.route("/api/meme-board", methods=["GET"])
def meme_board_get():
    return jsonify(lade_meme_board())

@app.route("/api/meme-board", methods=["POST"])
def meme_board_save():
    try:
        data = request.get_json()
        with open(MEME_KONFIG, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/meme-sound-upload", methods=["POST"])
def meme_sound_upload():
    try:
        if "file" not in request.files:
            return jsonify({"error": "Keine Datei"}), 400
        file = request.files["file"]
        if not file.filename.lower().endswith(('.mp3', '.wav', '.ogg')):
            return jsonify({"error": "Nur MP3, WAV oder OGG erlaubt"}), 400
        dateiname = secure_filename(file.filename)
        file.save(os.path.join(SOUNDS_DIR, dateiname))
        return jsonify({"status": "ok", "dateiname": dateiname})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/gifs-liste")
def gifs_liste():
    dateien = sorted(f for f in os.listdir(GIFS_DIR) if f.lower().endswith(('.gif', '.mp4', '.webp')))
    return jsonify({"dateien": dateien})

@app.route("/api/giphy-search")
def giphy_search():
    q = request.args.get("q", "").strip()
    key = giphy_api_key()
    if not key:
        return jsonify({"error": "Kein Giphy-API-Key – bitte GIPHY_API_KEY in .env auf dem Pi setzen"}), 400
    if not q:
        return jsonify({"results": []})
    if not _requests:
        return jsonify({"error": "requests-Bibliothek nicht installiert"}), 500
    try:
        r = _requests.get("https://api.giphy.com/v1/gifs/search", params={
            "api_key": key, "q": q, "limit": 15, "rating": "pg-13", "lang": "de"
        }, timeout=8)
        d = r.json()
        ergebnisse = [{
            "id": g["id"],
            "titel": g.get("title") or q,
            "vorschau": g["images"]["fixed_width_small"]["url"],
            "gif_url": g["images"]["fixed_width"]["url"],
        } for g in d.get("data", [])]
        return jsonify({"results": ergebnisse})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/giphy-download", methods=["POST"])
def giphy_download():
    try:
        data = request.get_json()
        gif_url = data.get("gif_url")
        gif_id = data.get("id", "gif")
        if not gif_url:
            return jsonify({"error": "Keine GIF-URL"}), 400
        if not _requests:
            return jsonify({"error": "requests-Bibliothek nicht installiert"}), 500
        dateiname = secure_filename(f"giphy_{gif_id}.gif")
        r = _requests.get(gif_url, timeout=15)
        with open(os.path.join(GIFS_DIR, dateiname), "wb") as f:
            f.write(r.content)
        return jsonify({"status": "ok", "dateiname": dateiname})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/system/info", methods=["GET"])
def system_info():
    import subprocess
    try:
        ip = subprocess.check_output("hostname -I", shell=True).decode().strip().split()[0]
    except: ip = "Unbekannt"
    try:
        wlan = subprocess.check_output("iwgetid -r", shell=True).decode().strip()
    except: wlan = "Kein WLAN"
    try:
        hostname = subprocess.check_output("hostname", shell=True).decode().strip()
    except: hostname = "schlagfertig"
    try:
        df = subprocess.check_output("df -h / | tail -1", shell=True).decode().strip().split()
        speicher = f"{df[2]} von {df[1]} genutzt ({df[4]})"
    except: speicher = "Unbekannt"
    try:
        temp = subprocess.check_output("vcgencmd measure_temp", shell=True).decode().strip().replace("temp=","")
    except: temp = "Unbekannt"
    try:
        version_datei = os.path.join(BASIS, "VERSION")
        version = open(version_datei).read().strip() if os.path.exists(version_datei) else "?"
    except: version = "?"
    try:
        commit = subprocess.check_output(
            "git -C " + BASIS + " rev-parse --short HEAD 2>/dev/null",
            shell=True).decode().strip()
    except: commit = ""
    version_str = f"v{version}" + (f" ({commit})" if commit else "")
    return jsonify({"ip":ip,"wlan":wlan,"hostname":hostname,"speicher":speicher,"temperatur":temp,"version":version_str})

@app.route("/api/system/passwort", methods=["POST"])
def system_passwort():
    try:
        data = request.get_json()
        neues_pw = data.get("passwort","")
        if len(neues_pw) < 6:
            return jsonify({"error": "Zu kurz"}), 400
        cfg = lese_oder_erstelle_config()
        cfg["admin_passwort"] = neues_pw
        with open(KONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/system/shutdown", methods=["POST"])
def system_shutdown():
    import threading
    def do_shutdown():
        import time
        time.sleep(1)
        os.system("sudo shutdown -h now")
    threading.Thread(target=do_shutdown, daemon=True).start()
    return jsonify({"status": "ok"})

@app.route("/api/system/reboot", methods=["POST"])
def system_reboot():
    import threading
    def do_reboot():
        import time
        time.sleep(1)
        os.system("sudo reboot")
    threading.Thread(target=do_reboot, daemon=True).start()
    return jsonify({"status": "ok"})

def _git(args, timeout=10):
    """Run a git command with safe.directory=* to avoid ownership errors."""
    return subprocess.check_output(
        ["git", "-c", "safe.directory=*", "-C", BASIS] + args,
        timeout=timeout, stderr=subprocess.DEVNULL
    ).decode().strip()

def _git_run(args, timeout=15):
    subprocess.run(
        ["git", "-c", "safe.directory=*", "-C", BASIS] + args,
        timeout=timeout, capture_output=True
    )

@app.route("/api/system/update-check")
def system_update_check():
    try:
        _git_run(["fetch", "origin", "main"])
        aktuell = _git(["rev-parse", "--short", "HEAD"])
        try:
            neu = _git(["rev-parse", "--short", "origin/main"])
        except Exception:
            # fetch failed / no remote tracking — report current as latest
            version_datei = os.path.join(BASIS, "VERSION")
            akt_version = open(version_datei).read().strip() if os.path.exists(version_datei) else ""
            return jsonify({
                "aktuell": aktuell, "neu": aktuell,
                "version_aktuell": f"v{akt_version}" if akt_version else aktuell,
                "version_neu": "", "update_verfuegbar": False,
                "nachricht": "", "fetch_fehler": True,
            })
        try:
            msg = _git(["log", "-1", "--format=%s", "origin/main"])
        except Exception:
            msg = ""
        try:
            neue_version = _git(["show", "origin/main:VERSION"])
        except Exception:
            neue_version = ""
        try:
            version_datei = os.path.join(BASIS, "VERSION")
            akt_version = open(version_datei).read().strip() if os.path.exists(version_datei) else ""
        except Exception:
            akt_version = ""
        return jsonify({
            "aktuell": aktuell,
            "neu": neu,
            "version_aktuell": f"v{akt_version}" if akt_version else aktuell,
            "version_neu": f"v{neue_version}" if neue_version else neu,
            "update_verfuegbar": aktuell != neu,
            "nachricht": msg if aktuell != neu else "",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

_FLUTTER_REBUILD_FLAG = "/tmp/schlagfertig-flutter-rebuild-pending"

def _pruefe_flutter_rebuild_nach_start():
    """Nach Server-Neustart: wenn Flag von do_update() gesetzt wurde, Flutter-Display
    neu starten damit start-display.sh einen Rebuild auslöst."""
    if not os.path.exists(_FLUTTER_REBUILD_FLAG):
        return
    try:
        os.remove(_FLUTTER_REBUILD_FLAG)
    except Exception:
        pass
    def _verzoegert_flutter_killen():
        import time
        time.sleep(15)  # Warten bis start-display.sh nach Server-Neustart läuft
        subprocess.run(["pkill", "-f", "release/bundle/schlagfertig"], capture_output=True)
        print("Flutter-Display neu gestartet – start-display.sh löst Rebuild aus")
    threading.Thread(target=_verzoegert_flutter_killen, daemon=True).start()


@app.route("/api/system/update", methods=["POST"])
def system_update():
    def do_update():
        import time
        try:
            _git_run(["pull", "origin", "main"], timeout=60)
            venv_pip = os.path.join(BASIS, "env", "bin", "pip")
            if os.path.exists(venv_pip):
                subprocess.run(
                    [venv_pip, "install", "-q", "-r", os.path.join(BASIS, "requirements.txt")],
                    timeout=120, capture_output=True
                )
        except Exception:
            pass
        # Flag setzen: nach Server-Neustart Flutter beenden → start-display.sh baut neu
        try:
            open(_FLUTTER_REBUILD_FLAG, "w").close()
        except Exception:
            pass
        time.sleep(1)
        os.system("sudo systemctl restart schlagfertig")
    threading.Thread(target=do_update, daemon=True).start()
    return jsonify({"status": "ok"})

@app.route("/api/system/logs")
def system_logs():
    try:
        result = subprocess.run(
            ["journalctl", "-u", "schlagfertig", "-u", "schlagfertig-buzzer",
             "--no-pager", "-n", "500", "--output=short-iso"],
            capture_output=True, text=True, timeout=10
        )
        inhalt = result.stdout or "(keine Logs verfügbar)"
        hostname = subprocess.check_output(["hostname"], timeout=3).decode().strip()
        from datetime import datetime
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        dateiname = f"schlagfertig-log-{hostname}-{ts}.txt"
        from flask import Response
        return Response(
            inhalt,
            mimetype="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{dateiname}"'}
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/debug/status")
def debug_status():
    """Zeigt was gerade auf dem System läuft – für Diagnose."""
    import shutil
    result = subprocess.run(["ps", "aux"], capture_output=True, text=True)
    procs = [l for l in result.stdout.splitlines()
             if any(k in l for k in ("chromium", "quiz_buzzer", "python"))]
    chromium_sg = [l for l in procs if "chromium-sg" in l]
    chromium_display = [l for l in procs if "chromium" in l and "chromium-sg" not in l]
    buzzer = [l for l in procs if "quiz_buzzer" in l]
    try:
        with open(BUZZER_LOG) as f:
            buzzer_log = f.read()[-3000:]
    except Exception:
        buzzer_log = "(kein Log)"
    return jsonify({
        "chromium_spiel": chromium_sg,
        "chromium_display": chromium_display,
        "quiz_buzzer": buzzer,
        "spiel_prozess_lebt": spiel_laeuft(),
        "tmp_sg": os.listdir("/tmp") if os.path.exists("/tmp") else [],
        "buzzer_log": buzzer_log,
        "xrandr": subprocess.run(
            ["xrandr"], capture_output=True, text=True,
            env={**os.environ, "DISPLAY": ":0"}
        ).stdout,
    })

@app.route("/api/notfall-reset", methods=["POST"])
def notfall_reset():
    """Killt alle Spiel-Chromium-Instanzen und startet quiz_buzzer.py neu."""
    import shutil, signal as _signal
    # Alle schlagfertig-Chromium-Instanzen killen
    subprocess.run(["pkill", "-9", "-f", "chromium-sg"], check=False)
    import time as _time_local
    _time_local.sleep(0.5)
    # quiz_buzzer.py neu starten
    stoppe_pygame()
    _time_local.sleep(0.5)
    starte_quiz()
    return jsonify({"status": "ok", "meldung": "Reset durchgeführt"})

@app.route("/api/system/logs/upload", methods=["POST"])
def system_logs_upload():
    try:
        result = subprocess.run(
            ["journalctl", "-u", "schlagfertig", "-u", "schlagfertig-buzzer",
             "--no-pager", "-n", "500", "--output=short-iso"],
            capture_output=True, text=True, timeout=10
        )
        inhalt = result.stdout or "(keine Logs verfügbar)"
        hostname = subprocess.check_output(["hostname"], timeout=3).decode().strip()
        from datetime import datetime
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        dateiname = f"{hostname}-{ts}.txt"

        if not SUPABASE_ANON_KEY:
            return jsonify({"error": "SUPABASE_ANON_KEY nicht gesetzt"}), 503

        import urllib.request as _ur
        upload_url = f"{SUPABASE_BASE}/storage/v1/object/logs/{dateiname}"
        req = _ur.Request(
            upload_url,
            data=inhalt.encode("utf-8"),
            headers={
                "apikey": SUPABASE_ANON_KEY,
                "Authorization": f"Bearer {SUPABASE_ANON_KEY}",
                "Content-Type": "text/plain",
            },
            method="POST"
        )
        with _ur.urlopen(req, timeout=15) as r:
            r.read()

        public_url = f"{SUPABASE_BASE}/storage/v1/object/public/logs/{dateiname}"
        return jsonify({"status": "ok", "url": public_url, "dateiname": dateiname})
    except Exception as e:
        body = getattr(e, "read", lambda: b"")()
        if hasattr(body, "decode"):
            body = body.decode("utf-8", errors="replace")
        if "bucket" in body.lower() or "not found" in body.lower():
            return jsonify({"error": "Supabase-Bucket 'logs' fehlt. Bitte im Supabase-Dashboard anlegen (öffentlich, anon-Insert erlaubt)."}), 503
        return jsonify({"error": str(e)}), 502

@app.route("/admin")
def admin_page():
    return send_from_directory(os.path.join(BASIS, "static"), "admin.html")

@app.route("/api/buzzer/geraete")
def buzzer_geraete_liste():
    import time as _time
    now = _time.time()
    result = {}
    for nr, info in buzzer_geraete.items():
        result[str(nr)] = {**info, 'sekunden_seit_ping': round(now - info.get('zuletzt', now), 1)}
    return jsonify(result)

@app.route("/api/firmware/upload", methods=["POST"])
def firmware_upload():
    if "firmware" not in request.files:
        return jsonify({"error": "Keine Datei"}), 400
    f = request.files["firmware"]
    if not f.filename.endswith(".bin"):
        return jsonify({"error": "Nur .bin-Dateien erlaubt"}), 400
    pfad = os.path.join(FIRMWARE_DIR, "latest.bin")
    f.save(pfad)
    return jsonify({"status": "ok", "groesse": os.path.getsize(pfad)})

@app.route("/api/firmware/latest.bin")
def firmware_download():
    pfad = os.path.join(FIRMWARE_DIR, "latest.bin")
    if not os.path.exists(pfad):
        return jsonify({"error": "Keine Firmware vorhanden"}), 404
    from flask import send_file
    return send_file(pfad, as_attachment=True, download_name="latest.bin",
                     mimetype="application/octet-stream")

@app.route("/api/firmware/status")
def firmware_status():
    pfad = os.path.join(FIRMWARE_DIR, "latest.bin")
    if os.path.exists(pfad):
        import datetime
        mtime = os.path.getmtime(pfad)
        return jsonify({
            "vorhanden": True,
            "groesse": os.path.getsize(pfad),
            "datum": datetime.datetime.fromtimestamp(mtime).strftime("%d.%m.%Y %H:%M"),
        })
    return jsonify({"vorhanden": False})

@app.route("/einstellungen")
def einstellungen_page():
    return send_from_directory(BASIS, "einstellungen.html")

@app.route("/appstore")
def appstore_page():
    return send_from_directory(BASIS, "appstore.html")

INSTALLIERT_DATEI = os.path.join(BASIS, "installierte_spiele.json")

def _lade_installiert():
    try:
        with open(INSTALLIERT_DATEI, encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()

def _speichere_installiert(ids):
    with open(INSTALLIERT_DATEI, "w", encoding="utf-8") as f:
        json.dump(sorted(ids), f, ensure_ascii=False, indent=2)

@app.route("/api/appstore/katalog")
def appstore_katalog():
    pfad = os.path.join(BASIS, "spiele_katalog.json")
    if not os.path.exists(pfad):
        return jsonify([])
    with open(pfad, encoding="utf-8") as f:
        katalog = json.load(f)
    installiert = _lade_installiert()
    for eintrag in katalog:
        eintrag["installiert"] = eintrag["id"] in installiert or bool(eintrag.get("vorinstalliert"))
    return jsonify(katalog)

@app.route("/api/appstore/installieren", methods=["POST"])
def appstore_installieren():
    d = request.get_json() or {}
    spiel_id = d.get("id", "").strip()
    if not spiel_id:
        return jsonify({"error": "ID fehlt"}), 400
    installiert = _lade_installiert()
    installiert.add(spiel_id)
    _speichere_installiert(installiert)
    return jsonify({"status": "ok"})

@app.route("/api/appstore/deinstallieren", methods=["POST"])
def appstore_deinstallieren():
    d = request.get_json() or {}
    spiel_id = d.get("id", "").strip()
    installiert = _lade_installiert()
    installiert.discard(spiel_id)
    _speichere_installiert(installiert)
    return jsonify({"status": "ok"})

# ── 100 LEUTE – FRAGENVERWALTUNG ──
SUPABASE_100LEUTE_CSV  = f"{SUPABASE_BASE}/storage/v1/object/public/sync/fragen_100leute.csv"
SUPABASE_FASTFIVE_CSV  = f"{SUPABASE_BASE}/storage/v1/object/public/sync/fragen_fastfive.csv"
CSV_100LEUTE  = os.path.join(BASIS, "fragen_100leute.csv")
CSV_FASTFIVE  = os.path.join(BASIS, "fragen_fastfive.csv")

def _sb_familienduell_fragen(token=None):
    """Lädt alle Einträge aus fragen_familienduell via Supabase REST."""
    url = f"{SUPABASE_BASE}/rest/v1/fragen_familienduell?select=*&order=frage.asc"
    req = urllib.request.Request(url, headers=_sb_headers(token))
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())

def _speichere_familienduell_csv(fragen_roh):
    """Schreibt fragen_familienduell-Zeilen als fragen_100leute.csv."""
    header = ["Frage"]
    for i in range(1, 9):
        header += [f"Antwort{i}", f"Punkte{i}"]
    rows = [header]
    for f in fragen_roh:
        frage = (f.get("frage") or "").strip()
        if not frage:
            continue
        row = [frage]
        for i in range(1, 9):
            antwort = (f.get(f"antwort_{i}") or "").strip()
            punkte  = f.get(f"punkte_{i}")
            row += [antwort, str(punkte) if punkte is not None else ""]
        rows.append(row)
    with open(CSV_100LEUTE, "w", encoding="utf-8-sig", newline="") as fh:
        csv.writer(fh).writerows(rows)
    return len(rows) - 1

def _sync_100leute_stille():
    """Hauptfragen aus fragen_familienduell-Tabelle, FastFive weiterhin aus Storage."""
    # Hauptfragen: Supabase DB-Tabelle abfragen
    try:
        cfg   = lese_cloud_config()
        token = cfg.get("access_token") or None
        fragen = _sb_familienduell_fragen(token)
        if fragen:
            n = _speichere_familienduell_csv(fragen)
            print(f"100leute sync: {n} Fragen aus fragen_familienduell geladen")
    except Exception as e:
        print(f"100leute DB-sync Fehler: {e}")
    # FastFive: weiterhin aus Storage laden
    try:
        req = urllib.request.Request(SUPABASE_FASTFIVE_CSV,
                                     headers={"User-Agent": "Schlagfertig/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            content = r.read()
        with open(CSV_FASTFIVE, "wb") as fh:
            fh.write(content)
    except Exception:
        pass

@app.route("/api/100leute/fragen-liste")
def hundert_fragen_liste():
    fragen = spiel_100leute.lade_fragen(spiel_100leute.CSV_HAUPT)
    return jsonify([{"id": f["id"], "frage": f["frage"], "anzahl": len(f["antworten"])} for f in fragen])

@app.route("/api/100leute/fragen-info")
def hundert_fragen_info():
    def _zaehle(pfad):
        if not os.path.exists(pfad):
            return 0
        with open(pfad, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        return max(0, len(rows) - 1)  # minus Kopfzeile
    return jsonify({
        "haupt":    _zaehle(CSV_100LEUTE),
        "fastfive": _zaehle(CSV_FASTFIVE),
    })

@app.route("/api/100leute/fragen-upload", methods=["POST"])
def hundert_fragen_upload():
    pool = request.args.get("pool", "haupt")
    ziel = CSV_100LEUTE if pool == "haupt" else CSV_FASTFIVE
    if "file" not in request.files:
        return jsonify({"error": "Keine Datei"}), 400
    f = request.files["file"]
    raw = f.read()
    content = None
    for enc in ["utf-8-sig", "utf-8", "cp1252", "latin-1"]:
        try:
            content = raw.decode(enc); break
        except Exception:
            pass
    if content is None:
        return jsonify({"error": "Encoding nicht erkannt"}), 400
    rows = list(csv.reader(io.StringIO(content)))
    if len(rows) < 2:
        return jsonify({"error": "CSV leer oder nur Kopfzeile"}), 400
    with open(ziel, "w", encoding="utf-8", newline="") as out:
        out.write(content)
    return jsonify({"status": "ok", "anzahl": len(rows) - 1})

@app.route("/api/100leute/fragen-db-test")
def hundert_fragen_db_test():
    """Diagnose + Sync: lädt fragen_familienduell und speichert als CSV."""
    cfg   = lese_cloud_config()
    token = cfg.get("access_token") or None
    try:
        fragen = _sb_familienduell_fragen(token)
        if fragen:
            n = _speichere_familienduell_csv(fragen)
        else:
            n = 0
        return jsonify({"status": "ok", "geladen": len(fragen), "gespeichert": n,
                        "erste_frage": fragen[0].get("frage") if fragen else None,
                        "token_vorhanden": bool(token)})
    except urllib.error.HTTPError as e:
        body = e.read().decode() if hasattr(e, 'read') else ""
        return jsonify({"status": "fehler", "http_code": e.code, "details": body,
                        "token_vorhanden": bool(token)}), 200
    except Exception as e:
        return jsonify({"status": "fehler", "details": str(e),
                        "token_vorhanden": bool(token)}), 200

@app.route("/api/100leute/fragen-sync", methods=["POST"])
def hundert_fragen_sync():
    pool = (request.get_json() or {}).get("pool", "haupt")
    if pool == "haupt":
        try:
            cfg   = lese_cloud_config()
            token = cfg.get("access_token") or None
            fragen = _sb_familienduell_fragen(token)
            if not fragen:
                return jsonify({"error": "Keine Fragen in fragen_familienduell gefunden"}), 404
            n = _speichere_familienduell_csv(fragen)
            return jsonify({"status": "ok", "anzahl": n})
        except urllib.error.HTTPError as e:
            return jsonify({"error": f"Supabase HTTP {e.code}"}), 502
        except Exception as e:
            return jsonify({"error": str(e)}), 503
    # FastFive: weiterhin aus Storage
    try:
        req = urllib.request.Request(SUPABASE_FASTFIVE_CSV,
                                     headers={"User-Agent": "Schlagfertig/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            content = r.read().decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(content)))
        if len(rows) < 2:
            return jsonify({"error": "Datei aus Cloud ist leer"}), 400
        with open(CSV_FASTFIVE, "w", encoding="utf-8", newline="") as out:
            out.write(content)
        return jsonify({"status": "ok", "anzahl": len(rows) - 1})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return jsonify({"error": "Keine Cloud-Fragen gefunden. Bitte zuerst hochladen."}), 404
        return jsonify({"error": f"HTTP {e.code}"}), 502
    except Exception as e:
        return jsonify({"error": str(e)}), 503

@app.route("/spiele/<spiel_id>/moderator")
def spiel_moderator(spiel_id):
    pfad = os.path.join(BASIS, "spiele", spiel_id, "moderator.html")
    if not os.path.exists(pfad):
        return "Spiel nicht gefunden", 404
    return send_from_directory(os.path.join(BASIS, "spiele", spiel_id), "moderator.html")

@app.route("/spiele/<spiel_id>/beamer")
def spiel_beamer(spiel_id):
    pfad = os.path.join(BASIS, "spiele", spiel_id, "beamer.html")
    if not os.path.exists(pfad):
        return "Spiel nicht gefunden", 404
    return send_from_directory(os.path.join(BASIS, "spiele", spiel_id), "beamer.html")

@app.route("/api/api-keys-status")
def api_keys_status():
    return jsonify({
        "giphy":     bool(giphy_api_key()),
        "freesound": bool(freesound_api_key()),
    })

@app.route("/api/freesound-search")
def freesound_search():
    q   = request.args.get("q", "").strip()
    key = freesound_api_key()
    if not key:
        return jsonify({"error": "Kein Freesound-API-Key – bitte FREESOUND_API_KEY in .env auf dem Pi setzen"}), 400
    if not q:
        return jsonify({"results": []})
    if not _requests:
        return jsonify({"error": "requests-Bibliothek nicht installiert"}), 500
    try:
        r = _requests.get("https://freesound.org/apiv2/search/text/", params={
            "query": q, "token": key,
            "fields": "id,name,username,duration,previews",
            "filter": "duration:[0.5 TO 30]",
            "page_size": 15,
        }, timeout=10)
        d = r.json()
        ergebnisse = [{
            "id":       s["id"],
            "name":     s["name"],
            "nutzer":   s.get("username",""),
            "dauer":    round(s.get("duration", 0), 1),
            "vorschau": (s.get("previews") or {}).get("preview-hq-mp3",""),
        } for s in d.get("results", []) if (s.get("previews") or {}).get("preview-hq-mp3")]
        return jsonify({"results": ergebnisse})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/freesound-download", methods=["POST"])
def freesound_download():
    try:
        data      = request.get_json()
        vorschau  = data.get("vorschau_url","")
        sound_id  = data.get("id", "sound")
        name_roh  = data.get("name", f"freesound_{sound_id}")
        if not vorschau:
            return jsonify({"error": "Keine Vorschau-URL"}), 400
        if not _requests:
            return jsonify({"error": "requests-Bibliothek nicht installiert"}), 500
        r = _requests.get(vorschau, timeout=20)
        r.raise_for_status()
        basis = os.path.splitext(secure_filename(name_roh))[0] or f"freesound_{sound_id}"
        dateiname = f"{basis}.mp3"
        with open(os.path.join(SOUNDS_DIR, dateiname), "wb") as f:
            f.write(r.content)
        return jsonify({"status": "ok", "dateiname": dateiname})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/admin/rollen", methods=["GET"])
def admin_rollen_get():
    err = check_admin()
    if err: return err
    return jsonify({"admins": sorted(lese_admin_emails())})

@app.route("/api/admin/rollen", methods=["POST"])
def admin_rollen_post():
    err = check_admin()
    if err: return err
    d      = request.get_json() or {}
    aktion = d.get("aktion")  # "hinzufuegen" | "entfernen"
    email  = (d.get("email","")).strip().lower()
    if not email:
        return jsonify({"error": "E-Mail fehlt"}), 400
    admins = set(lese_admin_emails())
    if aktion == "hinzufuegen":
        admins.add(email)
    elif aktion == "entfernen":
        admins.discard(email)
    else:
        return jsonify({"error": "Unbekannte Aktion"}), 400
    schreibe_admin_emails(admins)
    return jsonify({"status": "ok", "admins": sorted(admins)})

# ── 100-LEUTE-MODUL REGISTRIEREN ──────────────────────────────────────────────
spiel_100leute.init_app(app, socketio, stop_pygame=stoppe_pygame, start_pygame=starte_quiz)
spiel_testspiel.init_app(app, socketio, stop_pygame=stoppe_pygame, start_pygame=starte_quiz)

def _deaktiviere_alten_buzzer_service():
    """Deaktiviert schlagfertig-buzzer.service falls noch aktiv (veraltete Installation).
    Dieser Service konkurriert mit server.py und verursacht einen Crash-Loop."""
    try:
        os.system("sudo systemctl stop schlagfertig-buzzer 2>/dev/null || true")
        os.system("sudo systemctl disable schlagfertig-buzzer 2>/dev/null || true")
    except Exception:
        pass

def _starte_mdns():
    """Macht diesen PC als schlagfertig.local im Netzwerk bekannt."""
    try:
        from zeroconf import ServiceInfo, Zeroconf
        ip = socket.gethostbyname(socket.gethostname())
        info = ServiceInfo(
            "_http._tcp.local.",
            "schlagfertig._http._tcp.local.",
            addresses=[socket.inet_aton(ip)],
            port=5000,
            properties={"path": "/"},
        )
        zc = Zeroconf()
        zc.register_service(info)
        print(f"mDNS: schlagfertig.local → {ip}")
    except ImportError:
        print("mDNS nicht verfügbar (pip install zeroconf)")
    except Exception as e:
        print(f"mDNS Fehler: {e}")

if __name__ == "__main__":
    print("Schlagfertig Server startet...")
    print("Erreichbar unter: http://schlagfertig.local:5000")
    _deaktiviere_alten_buzzer_service()
    _pruefe_flutter_rebuild_nach_start()
    threading.Thread(target=_starte_mdns, daemon=True).start()
    starte_quiz()
    print("Wartebildschirm gestartet!")
    socketio.run(app, host="0.0.0.0", port=5000, debug=False, allow_unsafe_werkzeug=True)

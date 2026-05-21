# -*- coding: utf-8 -*-
"""
Webportal für den Bilderrahmen.
Prozess 1: Läuft dauerhaft als eigener Service.

Beim ersten Start (kein WLAN konfiguriert):
  - Hotspot via hostapd + dnsmasq (SSID: Bilderrahmen)
  - Captive Portal: Benutzer wählt WLAN und gibt Passwort ein
  - Nach Erfolg: Hotspot aus, wpa_supplicant verbindet mit WLAN

Danach: Webportal über lokale IP erreichbar (für zukünftige Einstellungen).
"""
import subprocess
import logging
import logging.handlers
import os
import json
import time
import threading
import socket
import tempfile
import shutil
import ipaddress
import shlex
from urllib.parse import urlsplit, urlunsplit
from flask import Flask, render_template, request, redirect, url_for, jsonify
from werkzeug.serving import make_server

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_FILE = "/home/pi/webportal.log"
fileHandler = logging.handlers.TimedRotatingFileHandler(
    LOG_FILE, when="midnight", interval=1, backupCount=5
)
logFormatter = logging.Formatter(
    "%(asctime)s [%(threadName)-12.12s] [%(levelname)-5.5s]  %(message)s"
)
fileHandler.setFormatter(logFormatter)

logger = logging.getLogger("webportal")
logger.setLevel(logging.INFO)
logger.addHandler(fileHandler)

# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------
WIFI_CONFIG_FILE = "/home/pi/wifi_configured.flag"
HOTSPOT_MODE_FILE = "/home/pi/hotspot_mode.flag"
NFS_CONFIG_FILE = "/home/pi/nfs_config.json"
SMB_CREDENTIALS_FILE = "/home/pi/.smbcredentials"
WG_CONFIG_FILE = "/etc/wireguard/wg0.conf"
FRAME_CONFIG_FILE = "/home/pi/frame_config.json"
NFS_MOUNT_POINT = "/mnt/pictures"
FRAME_SERVICE = "bilderrahmen-frame.service"
HOTSPOT_SSID = "Bilderrahmen"
HOTSPOT_PASSWORD = "setup1234"
HOTSPOT_IP = "192.168.4.1"
WLAN_INTERFACE = "wlan0"
WPA_SUPPLICANT_CONF = "/etc/wpa_supplicant/wpa_supplicant.conf"
HTTP_PORT = 5000
HTTPS_PORT = 5443
HTTPS_CERT_DIR = "/home/pi/.webportal-tls"
HTTPS_CERT_FILE = os.path.join(HTTPS_CERT_DIR, "cert.pem")
HTTPS_KEY_FILE = os.path.join(HTTPS_CERT_DIR, "key.pem")
HTTPS_SERVER_READY = False
DEFAULT_FRAME_CONFIG = {
    "interval": 45,
    "off_time": "23:00",
    "on_time": "07:30",
    "show_image_date": True,
}
SPLASH_TITLE_FONT_SIZE = 56

app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))

TTY_DEVICE = "/dev/tty1"


# ---------------------------------------------------------------------------
# Hilfsfunktionen
# ---------------------------------------------------------------------------
def show_tty_splash(*lines):
    """Generiert ein PNG mit den Zeilen und zeigt es per fbi auf dem Framebuffer."""
    try:
        from PIL import Image, ImageDraw, ImageFont

        WIDTH, HEIGHT = 1920, 1080
        img = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Fonts laden
        font = None
        for path in ["/usr/share/fonts/truetype/lato/Lato-Light.ttf",
                      "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
            try:
                font = ImageFont.truetype(path, 36)
                break
            except OSError:
                continue
        if not font:
            font = ImageFont.load_default()

        font_small = None
        for path in ["/usr/share/fonts/truetype/lato/Lato-Light.ttf",
                      "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
            try:
                font_small = ImageFont.truetype(path, 28)
                break
            except OSError:
                continue
        if not font_small:
            font_small = font

        title_font = None
        for path in ["/usr/share/fonts/truetype/lato/Lato-Light.ttf",
                      "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
            try:
                title_font = ImageFont.truetype(path, SPLASH_TITLE_FONT_SIZE)
                break
            except OSError:
                continue
        if not title_font:
            title_font = font

        # --- Original Pi-Logo laden ---
        pi_logo = None
        try:
            logo_src = Image.open("/home/pi/pi_logo_original.png").convert("RGBA")
            datas = logo_src.getdata()
            new_data = []
            for item in datas:
                if item[0] > 240 and item[1] > 240 and item[2] > 240:
                    new_data.append((0, 0, 0, 0))
                else:
                    new_data.append(item)
            logo_src.putdata(new_data)
            lw, lh = logo_src.size
            target_h = 120
            pi_logo = logo_src.resize((int(lw * target_h / lh), target_h), Image.LANCZOS)
        except Exception:
            pi_logo = None

        # --- Titel-Zeile finden (robust, case-insensitive) ---
        title_text = None
        title_idx = -1
        for i, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                continue
            if "bilderrahmen" in stripped.casefold() or "webportal" in stripped.casefold():
                title_text = stripped
                title_idx = i
                break

        # Fallback: erste nicht-leere Zeile als Titel verwenden.
        if not title_text:
            for i, line in enumerate(lines):
                stripped = line.strip()
                if stripped:
                    title_text = stripped
                    title_idx = i
                    break

        if title_text:
            # Layout mit Himbeere und Linien
            bbox = draw.textbbox((0, 0), title_text, font=title_font)
            title_w = bbox[2] - bbox[0]
            title_h = bbox[3] - bbox[1]

            # Alle übrigen Zeilen (ohne Titel) zählen
            other_lines = [l for i, l in enumerate(lines) if i != title_idx and l.strip()]
            content_height = title_h + 30 + len(other_lines) * 50 + 160  # Himbeere + Linien + Text
            start_y = (HEIGHT - content_height) // 2

            # Himbeere/Logo
            raspberry_cy = start_y + 70
            if pi_logo:
                lw, lh = pi_logo.size
                img.paste(pi_logo, (WIDTH // 2 - lw // 2, raspberry_cy - lh // 2), pi_logo)

            # Titel
            title_x = (WIDTH - title_w) // 2
            title_y = raspberry_cy + 100
            line_margin = 20
            line_x1 = title_x - line_margin
            line_x2 = title_x + title_w + line_margin

            # Goldene Linie über Titel
            draw.line([line_x1, title_y - 18, line_x2, title_y - 18], fill=(180, 140, 50), width=1)
            # Titel
            draw.text((title_x, title_y), title_text, fill=(200, 200, 200), font=title_font)
            # Goldene Linie unter Titel
            actual_bbox = draw.textbbox((title_x, title_y), title_text, font=title_font)
            line_bot_y = actual_bbox[3] + 18
            draw.line([line_x1, line_bot_y, line_x2, line_bot_y], fill=(200, 160, 60), width=1)

            # Restliche Zeilen darunter
            y = line_bot_y + 20
            for i, line in enumerate(lines):
                if i == title_idx:
                    continue
                text = line.strip()
                if not text:
                    y += 25
                    continue
                if "http" in text:
                    bbox = draw.textbbox((0, 0), text, font=font)
                    x = (WIDTH - (bbox[2] - bbox[0])) // 2
                    draw.text((x, y), text, fill=(210, 140, 50), font=font)
                elif ":" in text:
                    bbox = draw.textbbox((0, 0), text, font=font_small)
                    x = (WIDTH - (bbox[2] - bbox[0])) // 2
                    draw.text((x, y), text, fill=(200, 200, 200), font=font_small)
                else:
                    bbox = draw.textbbox((0, 0), text, font=font_small)
                    x = (WIDTH - (bbox[2] - bbox[0])) // 2
                    draw.text((x, y), text, fill=(150, 150, 150), font=font_small)
                y += 50
        else:
            # Fallback: kein Titel gefunden, einfach zentriert zeichnen
            line_height = 50
            total_height = len(lines) * line_height
            y = (HEIGHT - total_height) // 2
            for line in lines:
                text = line.strip()
                if not text:
                    y += line_height
                    continue
                bbox = draw.textbbox((0, 0), text, font=font_small)
                x = (WIDTH - (bbox[2] - bbox[0])) // 2
                draw.text((x, y), text, fill=(150, 150, 150), font=font_small)
                y += line_height

        tmp_path = "/tmp/webportal_splash.png"
        img.save(tmp_path, "PNG")

        # Altes fbi beenden und neues Bild anzeigen
        subprocess.run("killall fbi", shell=True, capture_output=True)
        time.sleep(0.3)
        subprocess.run(f"fbi -T 1 -d /dev/fb0 --noverbose -a {tmp_path}",
                       shell=True, stdin=open("/dev/tty1"), capture_output=False)
        logger.info("Splash-PNG angezeigt: %s", " | ".join(lines))
    except Exception as e:
        logger.warning("Splash-Anzeige fehlgeschlagen: %s", e)


def run_cmd(cmd, timeout=30):
    """Führt Shell-Kommando aus, gibt (returncode, stdout, stderr) zurück."""
    logger.info("CMD: %s", cmd)
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    logger.info("RC=%d stdout=%s stderr=%s", result.returncode, result.stdout.strip(), result.stderr.strip())
    return result.returncode, result.stdout.strip(), result.stderr.strip()


def get_current_ip_addresses():
    """Liefert die aktuell bekannten IPv4-Adressen inklusive Hotspot-Adresse."""
    rc, out, _ = run_cmd("hostname -I")
    addresses = [ip for ip in out.split() if ip]
    for fallback_ip in ("127.0.0.1", HOTSPOT_IP):
        if fallback_ip not in addresses:
            addresses.append(fallback_ip)
    return addresses


def get_portal_urls(ip=None):
    """Liefert HTTP- und HTTPS-URL des Webportals."""
    if ip is None:
        ip = get_local_ip()
    return {
        "http": f"http://{ip}:{HTTP_PORT}",
        "https": f"https://{ip}:{HTTPS_PORT}",
    }


def get_portal_splash_lines(ip=None):
    """Zeilen für Splash-Ausgabe mit HTTP- und HTTPS-URL."""
    urls = get_portal_urls(ip)
    return [
        "Webportal:",
        f"  HTTP:   {urls['http']}",
        f"  HTTPS:  {urls['https']}",
    ]


def ensure_https_certificate():
    """Erzeugt bei Bedarf ein selbstsigniertes Zertifikat für das lokale HTTPS-Portal."""
    if os.path.exists(HTTPS_CERT_FILE) and os.path.exists(HTTPS_KEY_FILE):
        return True

    os.makedirs(HTTPS_CERT_DIR, exist_ok=True)
    addresses = get_current_ip_addresses()
    alt_names = "\n".join(
        f"IP.{index} = {address}" for index, address in enumerate(addresses, start=1)
    )
    openssl_config = f"""[req]
default_bits = 2048
prompt = no
default_md = sha256
distinguished_name = dn
x509_extensions = v3_req

[dn]
CN = Bilderrahmen Webportal

[v3_req]
subjectAltName = @alt_names

[alt_names]
{alt_names}
"""

    temp_config_path = None
    try:
        with tempfile.NamedTemporaryFile("w", delete=False) as temp_config:
            temp_config.write(openssl_config)
            temp_config_path = temp_config.name

        cmd = (
            f"openssl req -x509 -nodes -days 825 -newkey rsa:2048 "
            f"-keyout {HTTPS_KEY_FILE} -out {HTTPS_CERT_FILE} "
            f"-config {temp_config_path} -extensions v3_req"
        )
        rc, _, err = run_cmd(cmd, timeout=60)
        if rc != 0:
            logger.error("HTTPS-Zertifikat konnte nicht erzeugt werden: %s", err)
            return False

        os.chmod(HTTPS_KEY_FILE, 0o600)
        os.chmod(HTTPS_CERT_FILE, 0o644)
        logger.info("HTTPS-Zertifikat erzeugt unter %s", HTTPS_CERT_FILE)
        return True
    except OSError as exc:
        logger.error("HTTPS-Zertifikat konnte nicht geschrieben werden: %s", exc)
        return False
    finally:
        if temp_config_path and os.path.exists(temp_config_path):
            os.remove(temp_config_path)


def start_https_server():
    """Startet zusätzlich einen HTTPS-Server auf separatem Port."""
    global HTTPS_SERVER_READY
    HTTPS_SERVER_READY = False

    if not ensure_https_certificate():
        return None

    try:
        https_server = make_server(
            "0.0.0.0",
            HTTPS_PORT,
            app,
            threaded=True,
            ssl_context=(HTTPS_CERT_FILE, HTTPS_KEY_FILE),
        )
    except Exception as exc:
        logger.error("HTTPS-Server konnte nicht gestartet werden: %s", exc)
        return None

    server_thread = threading.Thread(
        target=https_server.serve_forever,
        daemon=True,
        name="https-server",
    )
    server_thread.start()
    HTTPS_SERVER_READY = True
    logger.info("HTTPS-Server startet auf Port %d", HTTPS_PORT)
    return https_server


def should_redirect_to_https():
    """Leitet normale HTTP-Aufrufe im WLAN auf HTTPS um, nicht aber im Hotspot."""
    if request.is_secure or request.method not in ("GET", "HEAD"):
        return False
    if not HTTPS_SERVER_READY:
        return False

    host = request.host.split(":", 1)[0]
    if host in (HOTSPOT_IP, "127.0.0.1", "localhost"):
        return False
    return True


@app.before_request
def redirect_http_to_https():
    """Erzwingt HTTPS für normale Browser-Aufrufe außerhalb des Hotspots."""
    if not should_redirect_to_https():
        return None

    parts = urlsplit(request.url)
    host = request.host.split(":", 1)[0]
    secure_url = urlunsplit((
        "https",
        f"{host}:{HTTPS_PORT}",
        parts.path,
        parts.query,
        "",
    ))
    return redirect(secure_url, code=302)


# ---------------------------------------------------------------------------
# WiFi-Status (über iw/ip, kein NetworkManager)
# ---------------------------------------------------------------------------
def is_wifi_connected():
    """Prüft ob wlan0 mit einem AP verbunden ist und eine brauchbare IPv4 hat."""
    return bool(get_connected_ssid() and get_wlan_ipv4())


def get_connected_ssid():
    """Liefert die aktuell verbundene SSID oder leeren String."""
    rc, out, _ = run_cmd(f"iwgetid -r {WLAN_INTERFACE}")
    if rc == 0 and out.strip():
        return out.strip()

    rc, out, _ = run_cmd(f"iw dev {WLAN_INTERFACE} link")
    if rc != 0 or "Not connected" in out:
        return ""

    for line in out.splitlines():
        line = line.strip()
        if line.startswith("SSID: "):
            return line.split(":", 1)[1].strip()
    return ""


def get_wlan_ipv4():
    """Liefert die globale IPv4 von wlan0 (ohne Link-Local) oder leeren String."""
    rc, out, _ = run_cmd(f"ip -o -4 addr show dev {WLAN_INTERFACE} scope global")
    if rc != 0 or not out:
        return ""

    for line in out.splitlines():
        parts = line.split()
        if "inet" not in parts:
            continue
        idx = parts.index("inet")
        if idx + 1 >= len(parts):
            continue
        address = parts[idx + 1].split("/", 1)[0]
        if address.startswith("169.254."):
            continue
        return address
    return ""


def scan_wifi_networks():
    """Scannt verfügbare WiFi-Netzwerke per iw scan (funktioniert auch im AP-Modus)."""
    rc, out, _ = run_cmd(f"iw dev {WLAN_INTERFACE} scan ap-force")
    networks = []
    seen = set()
    current_ssid = ""
    current_signal = 0
    current_security = "Open"
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("BSS "):
            # Vorheriges Netzwerk speichern
            if current_ssid and current_ssid not in seen:
                seen.add(current_ssid)
                networks.append({"ssid": current_ssid, "signal": str(current_signal),
                                 "security": current_security})
            current_ssid = ""
            current_signal = 0
            current_security = "Open"
        elif line.startswith("SSID: "):
            current_ssid = line[6:]
        elif line.startswith("signal: "):
            try:
                dbm = float(line.split()[1])
                current_signal = max(0, min(100, int(2 * (dbm + 100))))
            except (ValueError, IndexError):
                pass
        elif "WPA" in line or "RSN" in line:
            current_security = "WPA"
    # Letztes Netzwerk
    if current_ssid and current_ssid not in seen:
        seen.add(current_ssid)
        networks.append({"ssid": current_ssid, "signal": str(current_signal),
                         "security": current_security})
    networks.sort(key=lambda n: int(n["signal"]), reverse=True)
    return networks


# ---------------------------------------------------------------------------
# Hotspot-Steuerung (hostapd + dnsmasq als direkte Prozesse)
# ---------------------------------------------------------------------------
def start_hotspot():
    """Startet Hotspot: NM/wpa_supplicant stoppen, Interface zurücksetzen, hostapd, dnsmasq."""
    logger.info("Starte Hotspot SSID=%s", HOTSPOT_SSID)

    # Im Hotspot-Modus laufen weder Frame-Service noch VPN.
    if is_frame_running():
        stop_frame_service(show_portal=False)
    if is_wireguard_active():
        stop_wireguard()

    try:
        with open(HOTSPOT_MODE_FILE, "w") as f:
            f.write("1")
    except OSError as exc:
        logger.warning("Hotspot-Mode-Flag konnte nicht geschrieben werden: %s", exc)

    # WiFi-Radio entsperren
    run_cmd("rfkill unblock wifi")
    time.sleep(1)

    # NetworkManager stoppen — er belegt wlan0 und stört hostapd
    run_cmd("systemctl stop NetworkManager")
    time.sleep(1)

    # wpa_supplicant über systemd stoppen (verhindert auto-restart)
    run_cmd("systemctl stop wpa_supplicant")
    run_cmd(f"wpa_cli -i {WLAN_INTERFACE} terminate")
    run_cmd("killall -9 wpa_supplicant")
    time.sleep(1)

    # Alte Prozesse sicherheitshalber killen
    run_cmd("killall hostapd")
    run_cmd("killall dnsmasq")
    time.sleep(1)

    # Interface komplett zurücksetzen (down/up entfernt alte Treiber-Zustände)
    run_cmd(f"ip link set {WLAN_INTERFACE} down")
    time.sleep(1)
    run_cmd(f"ip addr flush dev {WLAN_INTERFACE}")
    run_cmd(f"ip link set {WLAN_INTERFACE} up")
    time.sleep(2)

    # WiFi Power Management deaktivieren — verhindert Sendeleistung-Drops
    run_cmd(f"iw dev {WLAN_INTERFACE} set power_save off")

    run_cmd(f"ip addr add {HOTSPOT_IP}/24 dev {WLAN_INTERFACE}")
    time.sleep(1)

    # hostapd direkt starten (nicht über systemctl)
    rc, _, err = run_cmd("hostapd -B /etc/hostapd/hostapd.conf")
    if rc != 0:
        logger.error("hostapd fehlgeschlagen: %s", err)
        return False
    time.sleep(2)

    # Prüfen ob hostapd läuft
    rc, _, _ = run_cmd("pgrep hostapd")
    if rc != 0:
        logger.error("hostapd-Prozess nicht gefunden")
        return False

    # dnsmasq direkt starten mit eigener Config
    rc, _, err = run_cmd("dnsmasq -C /etc/dnsmasq-hotspot.conf")
    if rc != 0:
        logger.error("dnsmasq fehlgeschlagen: %s", err)
        return False

    logger.info("Hotspot erfolgreich gestartet")
    show_tty_splash(
        "BILDERRAHMEN – Ersteinrichtung",
        "",
        "Mit folgendem WLAN verbinden:",
        f"  SSID:      {HOTSPOT_SSID}",
        f"  Passwort:  {HOTSPOT_PASSWORD}",
        "",
        "Dann im Browser öffnen:",
        f"  http://{HOTSPOT_IP}:{HTTP_PORT}",
    )
    return True


def stop_hotspot():
    """Stoppt Hotspot: hostapd und dnsmasq beenden, Interface zurücksetzen."""
    logger.info("Stoppe Hotspot")
    run_cmd("killall hostapd")
    run_cmd("killall dnsmasq")
    run_cmd(f"ip link set {WLAN_INTERFACE} down")
    time.sleep(1)
    run_cmd(f"ip addr flush dev {WLAN_INTERFACE}")
    run_cmd(f"ip link set {WLAN_INTERFACE} up")
    time.sleep(1)


# ---------------------------------------------------------------------------
# WiFi-Verbindung (wpa_supplicant)
# ---------------------------------------------------------------------------
_connect_status = {"state": "idle", "ssid": "", "message": "", "ip": ""}


def show_wifi_connecting_splash(ssid):
    """Zeigt den stabilen Verbindungs-Splash während WLAN-Wechsel."""
    show_tty_splash(
        "BILDERRAHMEN",
        "",
        "Verbinde mit WLAN...",
        f"SSID:  {ssid}",
    )


def connect_wifi_async(ssid, password):
    """Verbindet mit WiFi im Hintergrund: Hotspot aus, wpa_supplicant konfigurieren."""
    global _connect_status
    _connect_status = {"state": "connecting", "ssid": ssid, "message": "", "ip": ""}

    logger.info("Verbinde mit WLAN (async): %s", ssid)

    show_wifi_connecting_splash(ssid)

    # Beim WLAN-Wechsel laufende Datenpfade sauber stoppen, damit kein alter
    # Tunnel/Mount den Verbindungswechsel blockiert.
    if is_frame_running():
        logger.info("WLAN-Wechsel: stoppe Bilderrahmen-Service")
        stop_frame_service(show_portal=False)
        time.sleep(1)
    if is_wireguard_active():
        logger.info("WLAN-Wechsel: stoppe WireGuard-Tunnel")
        stop_wireguard()
        time.sleep(1)

    show_wifi_connecting_splash(ssid)

    # Hotspot stoppen
    stop_hotspot()
    time.sleep(2)

    show_wifi_connecting_splash(ssid)

    # NetworkManager und wpa_supplicant wieder starten
    run_cmd("systemctl start wpa_supplicant")
    run_cmd("systemctl start NetworkManager")
    run_cmd("systemctl enable wpa_supplicant")
    run_cmd("systemctl enable NetworkManager")
    time.sleep(3)

    run_cmd("nmcli radio wifi on")
    run_cmd(f"nmcli dev disconnect {WLAN_INTERFACE}")
    time.sleep(1)

    # Mit nmcli verbinden (NM verwaltet die Verbindung)
    safe_ssid = shlex.quote(ssid)
    if password:
        safe_password = shlex.quote(password)
        rc_connect, _, err_connect = run_cmd(
            f"nmcli --wait 25 dev wifi connect {safe_ssid} password {safe_password} ifname {WLAN_INTERFACE}",
            timeout=35,
        )
    else:
        rc_connect, _, err_connect = run_cmd(
            f"nmcli --wait 25 dev wifi connect {safe_ssid} ifname {WLAN_INTERFACE}",
            timeout=35,
        )
    if rc_connect != 0:
        logger.warning("nmcli meldet Fehler bei WLAN-Verbindung: %s", err_connect)

    show_wifi_connecting_splash(ssid)

    # Warte auf stabile Verbindung mit dem gewünschten SSID.
    connected = False
    connected_ip = ""
    for _ in range(25):
        current_ssid = get_connected_ssid()
        current_ip = get_wlan_ipv4()
        if current_ssid == ssid and current_ip:
            connected = True
            connected_ip = current_ip
            break
        time.sleep(2)

    if connected:
        logger.info("WLAN-Verbindung erfolgreich: %s", ssid)
        with open(WIFI_CONFIG_FILE, "w") as f:
            f.write(ssid)
        if os.path.exists(HOTSPOT_MODE_FILE):
            os.remove(HOTSPOT_MODE_FILE)
        ip = connected_ip or get_local_ip()
        _connect_status = {"state": "success", "ssid": ssid, "message": "Verbunden!", "ip": ip}
        show_tty_splash(
            "BILDERRAHMEN – Verbunden",
            "",
            f"WLAN:  {ssid}",
            f"IP:    {ip}",
            "",
            *get_portal_splash_lines(ip),
        )
    else:
        logger.error("WLAN-Verbindung fehlgeschlagen für: %s", ssid)
        # NM/wpa_supplicant wieder stoppen, Hotspot wieder starten
        run_cmd("systemctl stop NetworkManager")
        run_cmd("systemctl stop wpa_supplicant")
        start_hotspot()
        _connect_status = {"state": "failed", "ssid": ssid,
                           "message": "Verbindung fehlgeschlagen. Falsches Passwort?", "ip": ""}


def switch_to_hotspot_async():
    """Schaltet explizit vom WLAN in den Hotspot-Modus."""
    logger.info("Manueller Wechsel in Hotspot-Modus angefordert")
    show_tty_splash(
        "BILDERRAHMEN",
        "",
        "Wechsle in Hotspot-Modus...",
        f"SSID:  {HOTSPOT_SSID}",
    )

    # Bei manuellem Hotspot-Wechsel alte WLAN-Marke entfernen.
    if os.path.exists(WIFI_CONFIG_FILE):
        os.remove(WIFI_CONFIG_FILE)

    start_hotspot()


# ---------------------------------------------------------------------------
# Setup-Status Hilfsfunktionen
# ---------------------------------------------------------------------------
def get_setup_status():
    """Gibt den aktuellen Setup-Status als Dict zurück."""
    wifi_ok = is_wifi_connected() and os.path.exists(WIFI_CONFIG_FILE)
    nfs_conf = load_nfs_config()
    nfs_needs_wg = nfs_conf.get("use_wireguard", False) if nfs_conf else False
    wg_ok = os.path.exists(WG_CONFIG_FILE) and is_wireguard_active()
    nfs_ok = is_nfs_mounted()
    frame_running = is_frame_running()
    # Schritt 3 gilt nur dann als abgeschlossen, wenn der Bilderordner wirklich bereit ist.
    frame_ok = nfs_ok and frame_running
    return {
        "wifi": wifi_ok,
        "wireguard": wg_ok,
        "nfs": nfs_ok,
        "nfs_configured": nfs_conf is not None,
        "nfs_needs_wireguard": nfs_needs_wg,
        "frame": frame_ok,
        "all_done": wifi_ok and nfs_ok and frame_ok
    }


def is_wireguard_active():
    """Prüft ob WireGuard-Tunnel wg0 aktiv ist."""
    rc, out, _ = run_cmd("ip link show wg0")
    return rc == 0


def is_nfs_mounted():
    """Prüft ob NFS-Share gemountet ist."""
    rc, out, _ = run_cmd(f"mountpoint -q {NFS_MOUNT_POINT}")
    return rc == 0


def is_frame_running():
    """Prüft ob der Frame-Service läuft."""
    rc, out, _ = run_cmd(f"systemctl is-active {FRAME_SERVICE}")
    return out == "active"


def start_frame_service():
    """Aktiviert und startet den Frame-Service."""
    if os.path.exists(HOTSPOT_MODE_FILE) or not is_wifi_connected():
        logger.warning("Frame-Service-Start blockiert: kein aktives WLAN oder Hotspot-Modus")
        return False

    if not is_nfs_mounted():
        logger.warning("Frame-Service-Start übersprungen: Bilderordner ist nicht gemountet")
        return False

    # fbi killen — blockiert sonst Framebuffer/tty1 und verhindert xinit-Start
    run_cmd("killall fbi")
    time.sleep(0.5)
    run_cmd(f"systemctl enable {FRAME_SERVICE}")
    run_cmd(f"systemctl start {FRAME_SERVICE}")
    return True


def stop_frame_service(show_portal=True):
    """Stoppt den Frame-Service; optional Splash mit IP/Webportal anzeigen."""
    run_cmd(f"systemctl stop {FRAME_SERVICE}")
    time.sleep(1)
    if show_portal:
        ip = get_local_ip()
        show_tty_splash(
            "BILDERRAHMEN",
            "",
            f"IP:  {ip}",
            "",
            *get_portal_splash_lines(ip),
        )


def restart_frame_service_if_running():
    if is_frame_running() and is_nfs_mounted():
        run_cmd(f"systemctl restart {FRAME_SERVICE}")
        return True
    return False


# ---------------------------------------------------------------------------
# NFS-Konfiguration
# ---------------------------------------------------------------------------
def load_nfs_config():
    """Lädt NFS-Konfiguration aus JSON-Datei."""
    if not os.path.exists(NFS_CONFIG_FILE):
        return None
    try:
        with open(NFS_CONFIG_FILE, "r") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return None


def normalize_frame_time(value):
    if not value:
        raise ValueError("Zeitwert fehlt")
    value = value.strip()
    for time_format in ("%H:%M", "%H:%M:%S"):
        try:
            parsed = time.strptime(value, time_format)
            return time.strftime("%H:%M", parsed)
        except ValueError:
            continue
    raise ValueError("Ungültiges Zeitformat")


def load_frame_config():
    config = DEFAULT_FRAME_CONFIG.copy()
    if not os.path.exists(FRAME_CONFIG_FILE):
        return config
    try:
        with open(FRAME_CONFIG_FILE, "r") as f:
            stored_config = json.load(f)
    except (json.JSONDecodeError, IOError):
        return config

    interval = stored_config.get("interval", config["interval"])
    try:
        interval = int(interval)
        if interval <= 0:
            raise ValueError()
        config["interval"] = interval
    except (TypeError, ValueError):
        pass

    for key in ("off_time", "on_time"):
        try:
            config[key] = normalize_frame_time(stored_config.get(key, config[key]))
        except ValueError:
            pass
    config["show_image_date"] = bool(stored_config.get("show_image_date", config["show_image_date"]))
    return config


def save_frame_config(interval, off_time, on_time, show_image_date):
    config = {
        "interval": int(interval),
        "off_time": normalize_frame_time(off_time),
        "on_time": normalize_frame_time(on_time),
        "show_image_date": bool(show_image_date),
    }
    with open(FRAME_CONFIG_FILE, "w") as f:
        json.dump(config, f)
    return config


def save_nfs_config(server, share, username, use_wireguard):
    """Speichert NFS-Konfiguration in JSON-Datei."""
    config = {
        "server": server,
        "share": share,
        "username": username,
        "use_wireguard": use_wireguard,
    }
    with open(NFS_CONFIG_FILE, "w") as f:
        json.dump(config, f)
    return config


def load_wireguard_config():
    """Lädt die WireGuard-Konfiguration als Text."""
    if not os.path.exists(WG_CONFIG_FILE):
        return ""
    try:
        with open(WG_CONFIG_FILE, "r") as f:
            return f.read()
    except IOError:
        return ""


def validate_wireguard_config(config_text):
    """Prüft die Grundstruktur einer WireGuard-Konfiguration."""
    normalized = config_text.replace("\r\n", "\n").strip()
    if not normalized:
        return False, "WireGuard-Konfiguration fehlt."

    lowered = normalized.lower()
    if "[interface]" not in lowered:
        return False, "Abschnitt [Interface] fehlt."
    if "[peer]" not in lowered:
        return False, "Abschnitt [Peer] fehlt."
    if "privatekey" not in lowered:
        return False, "PrivateKey fehlt im [Interface]-Abschnitt."
    if "publickey" not in lowered:
        return False, "PublicKey fehlt im [Peer]-Abschnitt."
    return True, ""


def save_wireguard_config(config_text):
    """Speichert die WireGuard-Konfiguration mit sicheren Dateirechten."""
    normalized = config_text.replace("\r\n", "\n").strip() + "\n"
    os.makedirs(os.path.dirname(WG_CONFIG_FILE), exist_ok=True)

    if is_wireguard_active():
        stop_wireguard()
        time.sleep(1)

    with open(WG_CONFIG_FILE, "w") as f:
        f.write(normalized)
    os.chmod(WG_CONFIG_FILE, 0o600)
    logger.info("WireGuard-Konfiguration gespeichert: %s", WG_CONFIG_FILE)


def get_wireguard_preview(config_text):
    """Gibt eine für die Anzeige maskierte WireGuard-Konfiguration zurück."""
    masked_lines = []
    for raw_line in config_text.splitlines():
        line = raw_line.strip()
        lower = line.lower()
        if lower.startswith("privatekey") or lower.startswith("presharedkey"):
            if "=" in raw_line:
                key, value = raw_line.split("=", 1)
                value = value.strip()
                if len(value) > 12:
                    value = f"{value[:6]}...{value[-4:]}"
                else:
                    value = "***"
                masked_lines.append(f"{key.strip()} = {value}")
            else:
                masked_lines.append(raw_line)
        else:
            masked_lines.append(raw_line)
    return "\n".join(masked_lines)


def render_nfs_page(config, mounted=None, error=None, success=None, wg_message=None):
    """Render-Helfer für die NFS-Seite mit WireGuard-Infos."""
    wg_available = os.path.exists(WG_CONFIG_FILE)
    wg_active = is_wireguard_active()
    wg_config_text = load_wireguard_config()
    wg_preview = get_wireguard_preview(wg_config_text) if wg_config_text else ""
    return render_template(
        "setup_nfs.html",
        config=config,
        mounted=is_nfs_mounted() if mounted is None else mounted,
        error=error,
        success=success,
        wg_available=wg_available,
        wg_active=wg_active,
        wg_config_text=wg_config_text,
        wg_preview=wg_preview,
        wg_message=wg_message,
    )


def save_smb_credentials(username, password):
    """Speichert SMB-Zugangsdaten in separater Datei (nicht in fstab)."""
    with open(SMB_CREDENTIALS_FILE, "w") as f:
        f.write(f"username={username}\n")
        f.write(f"password={password}\n")
    os.chmod(SMB_CREDENTIALS_FILE, 0o600)
    logger.info("SMB-Credentials gespeichert")


def resolve_host(hostname):
    """Löst Hostnamen (inkl. .local via mDNS) zu IP-Adresse auf. Entfernt Port falls vorhanden."""
    # Port abtrennen falls vorhanden (z.B. "nas.local:445")
    port = None
    if ":" in hostname:
        parts = hostname.rsplit(":", 1)
        if parts[1].isdigit():
            hostname = parts[0]
            port = parts[1]
    try:
        ip = socket.getaddrinfo(hostname, None, socket.AF_INET)[0][4][0]
        logger.info("Hostname %s aufgelöst zu %s", hostname, ip)
        return ip, port
    except socket.gaierror:
        logger.warning("Hostname %s konnte nicht aufgelöst werden", hostname)
        return hostname, port


def get_wlan_network_cidr():
    """Liest das aktuelle WLAN-Subnetz als CIDR (z.B. 192.168.1.0/24)."""
    rc, out, _ = run_cmd(f"ip -o -4 addr show dev {WLAN_INTERFACE}")
    if rc != 0 or not out:
        return ""

    for part in out.split():
        if "/" in part and part.count(".") == 3:
            try:
                interface = ipaddress.ip_interface(part)
                return str(interface.network)
            except ValueError:
                continue
    return ""


def ensure_wlan_management_route():
    """Stellt sicher, dass das lokale WLAN-Subnetz über wlan0 erreichbar bleibt."""
    network_cidr = get_wlan_network_cidr()
    if not network_cidr:
        logger.warning("WLAN-Managementroute konnte nicht gesetzt werden: kein WLAN-Subnetz erkannt")
        return

    run_cmd(
        f"ip route replace {network_cidr} dev {WLAN_INTERFACE} proto static scope link metric 5"
    )
    logger.info("WLAN-Managementroute aktiv: %s über %s", network_cidr, WLAN_INTERFACE)


def mount_nfs(server, share, username, password):
    """Mountet CIFS/SMB-Share von Synology NAS."""
    resolved, port = resolve_host(server)
    # Führende/trailing Slashes im Share-Namen entfernen
    share = share.strip("/")
    smb_path = f"//{resolved}/{share}"
    logger.info("Mounte CIFS: %s -> %s", smb_path, NFS_MOUNT_POINT)
    run_cmd(f"mkdir -p {NFS_MOUNT_POINT}")
    # Erst unmounten falls schon gemountet
    run_cmd(f"umount {NFS_MOUNT_POINT}")
    # Credentials-Datei schreiben
    save_smb_credentials(username, password)
    opts = f"credentials={SMB_CREDENTIALS_FILE},uid=1000,gid=1000"
    if port:
        opts += f",port={port}"
    rc, _, err = run_cmd(
        f"mount -t cifs {smb_path} {NFS_MOUNT_POINT} -o {opts}"
    )
    if rc != 0:
        logger.error("CIFS-Mount fehlgeschlagen: %s", err)
        return False, err
    return True, ""


def unmount_nfs():
    """Unmountet NFS-Share."""
    run_cmd(f"umount -l {NFS_MOUNT_POINT}")


def auto_mount_nfs():
    """Mountet CIFS automatisch beim Start basierend auf gespeicherter Config."""
    config = load_nfs_config()
    if not config:
        return False
    if is_nfs_mounted():
        logger.info("NFS bereits gemountet")
        return True

    server = config.get("server", "")
    share = config.get("share", "")
    use_wg = config.get("use_wireguard", False)

    if not server or not share:
        return False
    if not os.path.exists(SMB_CREDENTIALS_FILE):
        logger.warning("Auto-Mount: Credentials-Datei fehlt")
        return False

    # WireGuard starten falls benötigt
    if use_wg:
        if not os.path.exists(WG_CONFIG_FILE):
            logger.warning("Auto-Mount: WireGuard-Config fehlt")
            return False
        if not is_wireguard_active():
            logger.info("Auto-Mount: Starte WireGuard-Tunnel")
            ok, err = start_wireguard()
            if not ok:
                logger.error("Auto-Mount: WireGuard fehlgeschlagen: %s", err)
                return False
            time.sleep(3)

    # CIFS mounten
    resolved, port = resolve_host(server)
    share = share.strip("/")
    smb_path = f"//{resolved}/{share}"
    logger.info("Auto-Mount: %s -> %s", smb_path, NFS_MOUNT_POINT)
    run_cmd(f"mkdir -p {NFS_MOUNT_POINT}")
    opts = f"credentials={SMB_CREDENTIALS_FILE},uid=1000,gid=1000"
    if port:
        opts += f",port={port}"
    rc, _, err = run_cmd(
        f"mount -t cifs {smb_path} {NFS_MOUNT_POINT} -o {opts}"
    )
    if rc != 0:
        logger.error("Auto-Mount fehlgeschlagen: %s", err)
        return False
    else:
        logger.info("Auto-Mount erfolgreich")
        return True


def start_wireguard():
    """Startet WireGuard-Tunnel."""
    if os.path.exists(HOTSPOT_MODE_FILE) or not is_wifi_connected():
        msg = "WireGuard-Start blockiert: kein aktives WLAN oder Hotspot-Modus."
        logger.warning(msg)
        return False, msg

    wg_quick = shutil.which("wg-quick")
    if not wg_quick:
        msg = "wg-quick nicht gefunden. Bitte Paket 'wireguard-tools' installieren."
        logger.error(msg)
        return False, msg

    rc, _, err = run_cmd(f"{wg_quick} up wg0")
    if rc != 0:
        if "resolvconf" in err and "not found" in err:
            err = (
                "resolvconf nicht gefunden. Bitte Paket 'openresolv' installieren "
                "oder DNS= in /etc/wireguard/wg0.conf entfernen."
            )
        logger.error("WireGuard-Start fehlgeschlagen: %s", err)
        return False, err

    # Manche WG-Configs setzen aggressive Default-Routen. Diese Zeile hält das
    # lokale WLAN-Subnetz weiterhin über wlan0 erreichbar (Webportal bleibt erreichbar).
    ensure_wlan_management_route()
    return True, ""


def stop_wireguard():
    """Stoppt WireGuard-Tunnel."""
    wg_quick = shutil.which("wg-quick")
    if not wg_quick:
        logger.warning("WireGuard-Stop übersprungen: wg-quick nicht gefunden")
        return
    run_cmd(f"{wg_quick} down wg0")


# ---------------------------------------------------------------------------
# Flask-Routen
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    """Hauptseite: Setup-Übersicht."""
    status = get_setup_status()
    return render_template("setup_overview.html", status=status, ip=get_local_ip(), frame_config=load_frame_config())


@app.route("/frame/settings", methods=["GET"])
def frame_settings():
    """Frame-Einstellungen anzeigen."""
    return render_template("setup_frame.html", config=load_frame_config(), error=None, success=None)


@app.route("/frame/settings", methods=["POST"])
def frame_settings_save():
    """Frame-Einstellungen speichern."""
    interval = request.form.get("interval", "").strip()
    off_time = request.form.get("off_time", "").strip()
    on_time = request.form.get("on_time", "").strip()
    show_image_date = request.form.get("show_image_date") == "on"

    form_config = {
        "interval": interval,
        "off_time": off_time,
        "on_time": on_time,
        "show_image_date": show_image_date,
    }

    try:
        interval_value = int(interval)
        if interval_value <= 0:
            raise ValueError()
    except ValueError:
        return render_template("setup_frame.html", config=form_config,
                               error="Intervall muss eine positive Zahl sein.", success=None)

    try:
        saved_config = save_frame_config(interval_value, off_time, on_time, show_image_date)
    except ValueError:
        return render_template("setup_frame.html", config=form_config,
                               error="Bitte gültige Uhrzeiten angeben.", success=None)

    restarted = restart_frame_service_if_running()
    success = "Einstellungen gespeichert."
    if restarted:
        success += " Der Bilderrahmen wurde neu gestartet."
    return render_template("setup_frame.html", config=saved_config, error=None, success=success)


@app.route("/wifi", methods=["GET"])
def wifi_setup():
    """WiFi-Konfigurationsseite."""
    networks = scan_wifi_networks()
    hotspot_mode = os.path.exists(HOTSPOT_MODE_FILE)
    return render_template("setup_wifi.html", networks=networks, error=None, hotspot_mode=hotspot_mode)


@app.route("/wifi/connect", methods=["POST"])
def wifi_connect():
    """WiFi-Verbindung herstellen — liefert sofort Warteseite, Verbindung läuft im Hintergrund."""
    ssid = request.form.get("ssid", "").strip()
    password = request.form.get("password", "").strip()

    if not ssid:
        networks = scan_wifi_networks()
        hotspot_mode = os.path.exists(HOTSPOT_MODE_FILE)
        return render_template(
            "setup_wifi.html",
            networks=networks,
            error="Bitte WLAN auswählen.",
            hotspot_mode=hotspot_mode,
        )

    # Starte Verbindung im Hintergrund-Thread
    thread = threading.Thread(target=connect_wifi_async, args=(ssid, password), daemon=True)
    thread.start()

    # Sofort "Verbinde..."-Seite ausliefern (bevor Hotspot runtergeht)
    return render_template("connecting.html", ssid=ssid)


@app.route("/wifi/status")
def wifi_status():
    """AJAX-Endpunkt: Status der laufenden Verbindung abfragen."""
    return jsonify(_connect_status)


@app.route("/wifi/hotspot", methods=["POST"])
def wifi_switch_hotspot():
    """Aktiviert den Hotspot-Modus manuell über die WLAN-Seite."""
    thread = threading.Thread(target=switch_to_hotspot_async, daemon=True)
    thread.start()

    return """<html><body style='background:#1a1a2e;color:#eee;display:flex;align-items:center;justify-content:center;height:100vh;font-family:sans-serif'>
<div style='text-align:center;max-width:540px;padding:1rem'>
<h2>Hotspot wird gestartet...</h2>
<p>Die aktuelle WLAN-Verbindung wird getrennt. Das ist normal.</p>
<p>Danach mit <strong>Bilderrahmen</strong> verbinden und <strong>http://192.168.4.1:5000</strong> aufrufen.</p>
</div></body></html>"""


@app.route("/wifi/scan")
def wifi_scan():
    """AJAX-Endpunkt: erneuter Scan."""
    networks = scan_wifi_networks()
    return jsonify(networks)


@app.route("/setup/status")
def setup_status_api():
    """AJAX-Endpunkt: Setup-Status abfragen."""
    return jsonify(get_setup_status())


@app.route("/frame/start", methods=["POST"])
def frame_start():
    """Startet den Bilderrahmen-Service."""
    started = start_frame_service()
    if started:
        time.sleep(2)
    return redirect(url_for("index"))


@app.route("/frame/stop", methods=["POST"])
def frame_stop():
    """Stoppt den Bilderrahmen-Service."""
    stop_frame_service()
    time.sleep(1)
    return redirect(url_for("index"))


@app.route("/nfs", methods=["GET"])
def nfs_setup():
    """NFS-Konfigurationsseite."""
    config = load_nfs_config()
    return render_nfs_page(config=config)


@app.route("/wireguard", methods=["GET"])
def wireguard_setup():
    """WireGuard-Konfiguration anzeigen und importieren."""
    return render_template(
        "setup_wireguard.html",
        config_text=load_wireguard_config(),
        wg_available=os.path.exists(WG_CONFIG_FILE),
        wg_active=is_wireguard_active(),
        error=None,
        success=None,
    )


@app.route("/wireguard/save", methods=["POST"])
def wireguard_save():
    """WireGuard-Konfiguration speichern."""
    config_text = request.form.get("config_text", "")
    is_valid, error = validate_wireguard_config(config_text)
    if not is_valid:
        return render_template(
            "setup_wireguard.html",
            config_text=config_text,
            wg_available=os.path.exists(WG_CONFIG_FILE),
            wg_active=is_wireguard_active(),
            error=error,
            success=None,
        )

    save_wireguard_config(config_text)
    return render_template(
        "setup_wireguard.html",
        config_text=load_wireguard_config(),
        wg_available=True,
        wg_active=is_wireguard_active(),
        error=None,
        success="WireGuard-Konfiguration gespeichert. Der Tunnel wird bei Bedarf automatisch gestartet.",
    )


@app.route("/nfs/save", methods=["POST"])
def nfs_save():
    """NFS-Konfiguration speichern und mounten."""
    server = request.form.get("server", "").strip()
    share = request.form.get("share", "").strip()
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()
    use_wg = request.form.get("use_wireguard") == "on"

    # Eingegebene Werte als config-dict für Template (damit Felder gefüllt bleiben)
    form_config = {"server": server, "share": share, "username": username, "use_wireguard": use_wg}

    if not server or not share or not username or not password:
        return render_nfs_page(config=form_config, error="Alle Felder sind Pflichtfelder.")

    # WireGuard starten falls gewählt
    if use_wg:
        if not os.path.exists(WG_CONFIG_FILE):
            return render_nfs_page(
                config=form_config,
                error="WireGuard-Konfiguration (/etc/wireguard/wg0.conf) fehlt.",
            )
        if not is_wireguard_active():
            ok, err = start_wireguard()
            if not ok:
                return render_nfs_page(
                    config=form_config,
                    error=f"WireGuard-Start fehlgeschlagen: {err}",
                )
        time.sleep(2)

    # CIFS mounten
    ok, err = mount_nfs(server, share, username, password)
    if not ok:
        return render_nfs_page(config=form_config, mounted=False, error=f"Mount fehlgeschlagen: {err}")

    # Konfiguration speichern
    save_nfs_config(server, share, username, use_wg)
    config = load_nfs_config()
    restarted = restart_frame_service_if_running()
    success = "NFS erfolgreich gemountet!"
    if restarted:
        success += " Bilderrahmen wurde neu gestartet."
    return render_nfs_page(config=config, mounted=True, success=success)


@app.route("/nfs/unmount", methods=["POST"])
def nfs_unmount_route():
    """NFS unmounten."""
    unmount_nfs()
    config = load_nfs_config()
    return render_nfs_page(config=config, mounted=False, success="NFS getrennt.")


@app.route("/wireguard/save-inline", methods=["POST"])
def wireguard_save_inline():
    """Speichert WireGuard-Konfiguration für Inline-Flow auf der NFS-Seite."""
    config_text = request.form.get("config_text", "")
    is_valid, error = validate_wireguard_config(config_text)
    if not is_valid:
        return jsonify({"ok": False, "message": error}), 400

    save_wireguard_config(config_text)
    preview = get_wireguard_preview(load_wireguard_config())
    return jsonify({
        "ok": True,
        "message": "WireGuard-Konfiguration gespeichert.",
        "preview": preview,
        "wg_available": True,
        "wg_active": is_wireguard_active(),
    })


@app.route("/wireguard/toggle", methods=["POST"])
def wireguard_toggle():
    """Startet oder stoppt den WireGuard-Tunnel manuell für einen Schnelltest."""
    action = request.form.get("action", "").strip().lower()
    if action not in ("on", "off"):
        return jsonify({"ok": False, "message": "Ungültige Aktion."}), 400

    if action == "on":
        if not os.path.exists(WG_CONFIG_FILE):
            return jsonify({"ok": False, "message": "wg0.conf fehlt."}), 400
        ok, err = start_wireguard()
        if not ok:
            return jsonify({"ok": False, "message": err}), 400
        return jsonify({"ok": True, "message": "VPN-Tunnel ist aktiv.", "wg_active": True})

    stop_wireguard()
    time.sleep(1)
    return jsonify({"ok": True, "message": "VPN-Tunnel gestoppt.", "wg_active": is_wireguard_active()})


@app.route("/wireguard/status", methods=["GET"])
def wireguard_status_inline():
    """Liefert den aktuellen WireGuard-Status für den Inline-Test auf der NFS-Seite."""
    return jsonify({
        "ok": True,
        "wg_available": os.path.exists(WG_CONFIG_FILE),
        "wg_active": is_wireguard_active(),
    })


@app.route("/wireguard/delete-inline", methods=["POST"])
def wireguard_delete_inline():
    """Löscht die wg0.conf für den Inline-Flow auf der NFS-Seite."""
    if is_wireguard_active():
        stop_wireguard()
        time.sleep(1)

    if os.path.exists(WG_CONFIG_FILE):
        os.remove(WG_CONFIG_FILE)
        logger.info("WireGuard-Konfiguration gelöscht: %s", WG_CONFIG_FILE)
        return jsonify({"ok": True, "message": "wg0.conf wurde gelöscht.", "wg_available": False, "wg_active": False})

    return jsonify({"ok": True, "message": "Keine wg0.conf vorhanden.", "wg_available": False, "wg_active": False})


@app.route("/nfs/delete", methods=["POST"])
def nfs_delete():
    """NFS-Konfiguration komplett löschen: unmount, credentials, config."""
    # Frame-Service stoppen falls er läuft (hält Dateien offen)
    if is_frame_running():
        stop_frame_service()
        time.sleep(1)
    unmount_nfs()
    # Credentials-Datei löschen
    if os.path.exists(SMB_CREDENTIALS_FILE):
        os.remove(SMB_CREDENTIALS_FILE)
    # Config-Datei löschen
    if os.path.exists(NFS_CONFIG_FILE):
        os.remove(NFS_CONFIG_FILE)
    logger.info("NFS-Konfiguration gelöscht")
    return redirect(url_for("index"))


@app.route("/system/restart", methods=["POST"])
def system_restart():
    """Raspberry Pi neustarten."""
    logger.info("System-Neustart angefordert")
    threading.Thread(target=lambda: (time.sleep(1), run_cmd("reboot")), daemon=True).start()
    return "<html><body style='background:#1a1a2e;color:#eee;display:flex;align-items:center;justify-content:center;height:100vh;font-family:sans-serif'><div style='text-align:center'><h2>&#x1F504; Neustart...</h2><p>Der Bilderrahmen startet neu.</p></div></body></html>"


@app.route("/system/shutdown", methods=["POST"])
def system_shutdown():
    """Raspberry Pi herunterfahren."""
    logger.info("System-Shutdown angefordert")
    threading.Thread(target=lambda: (time.sleep(1), run_cmd("shutdown -h now")), daemon=True).start()
    return "<html><body style='background:#1a1a2e;color:#eee;display:flex;align-items:center;justify-content:center;height:100vh;font-family:sans-serif'><div style='text-align:center'><h2>&#x23FB; Herunterfahren...</h2><p>Der Bilderrahmen wird ausgeschaltet.</p></div></body></html>"


def get_local_ip():
    """Gibt die lokale IP-Adresse zurück."""
    rc, out, _ = run_cmd("hostname -I")
    ips = out.split()
    # Hotspot-IP herausfiltern
    return next((ip for ip in ips if ip != HOTSPOT_IP), ips[0] if ips else "unbekannt")


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------
def main():
    logger.info("=== Webportal startet ===")
    start_https_server()

    hotspot_mode = os.path.exists(HOTSPOT_MODE_FILE)

    if hotspot_mode:
        logger.info("Hotspot-Modus aktiv: Frame-Service und VPN bleiben aus")
        if is_frame_running():
            stop_frame_service(show_portal=False)
        if is_wireguard_active():
            stop_wireguard()
        start_hotspot()
    elif not os.path.exists(WIFI_CONFIG_FILE):
        logger.info("Kein WLAN konfiguriert. Starte Hotspot für Ersteinrichtung.")
        start_hotspot()
    elif is_wifi_connected():
        logger.info("WLAN bereits verbunden.")
        ip = get_local_ip()
        show_tty_splash(
            "BILDERRAHMEN",
            "",
            f"IP:  {ip}",
            "",
            *get_portal_splash_lines(ip),
        )
        # NFS auto-mount nach WLAN-Verbindung
        if auto_mount_nfs():
            restart_frame_service_if_running()
    else:
        logger.info("WLAN konfiguriert aber nicht verbunden, warte...")
        show_tty_splash("BILDERRAHMEN", "", "Verbinde mit WLAN...")
        for _ in range(15):
            if is_wifi_connected():
                logger.info("WLAN verbunden.")
                ip = get_local_ip()
                show_tty_splash(
                    "BILDERRAHMEN",
                    "",
                    f"IP:  {ip}",
                    "",
                    *get_portal_splash_lines(ip),
                )
                # NFS auto-mount nach WLAN-Verbindung
                if auto_mount_nfs():
                    restart_frame_service_if_running()
                break
            time.sleep(2)
        else:
            logger.warning("WLAN-Verbindung fehlgeschlagen. Starte Hotspot.")
            start_hotspot()

    logger.info("HTTP-Server startet auf Port %d", HTTP_PORT)
    app.run(host="0.0.0.0", port=HTTP_PORT, debug=False)


if __name__ == "__main__":
    main()

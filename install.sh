#!/bin/bash
# Installationsskript für Bilderrahmen auf Raspberry Pi (Pi OS Lite Bookworm)
# Voraussetzung: Frisches Bookworm Lite, Dateien in /home/pi/
# Ausführen mit: cd /home/pi && sudo bash install.sh
#
# Dieses Skript installiert alles und startet nach Reboot den Hotspot.

set -e

echo "=== Bilderrahmen Installation ==="

sync_clock_if_possible() {
    echo "    Prüfe Systemzeit..."
    if command -v timedatectl >/dev/null 2>&1; then
        timedatectl set-ntp true >/dev/null 2>&1 || true
        for _ in $(seq 1 20); do
            if [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = "yes" ]; then
                echo "    NTP-Zeitsync aktiv"
                return 0
            fi
            sleep 1
        done
    fi
    echo "    NTP noch nicht synchron (fahre mit Fallback fort, falls nötig)"
    return 0
}

apt_update_safe() {
    set +e
    apt_output=$(apt-get update 2>&1)
    apt_rc=$?
    set -e

    if [ $apt_rc -eq 0 ]; then
        echo "$apt_output"
        return 0
    fi

    echo "$apt_output"
    if echo "$apt_output" | grep -qi "not valid yet"; then
        echo "    APT meldet 'not valid yet' (Systemzeit liegt zurück)."
        echo "    Starte einmaligen Fallback ohne Datumsprüfung..."
        apt-get -o Acquire::Check-Date=false update
        return 0
    fi

    return $apt_rc
}

# --- [1/4] Abhängigkeiten ---
echo "[1/4] Installiere Abhängigkeiten..."
sync_clock_if_possible
apt_update_safe
apt-get install -y python3-flask python3-pil python3-pil.imagetk \
                   xserver-xorg xinit x11-xserver-utils python3-tk \
                   hostapd dnsmasq fbi cifs-utils wireguard-tools openresolv openssl

# --- [2/4] Config-Dateien schreiben ---
echo "[2/4] Schreibe Config-Dateien..."

# hostapd-Konfiguration
cat > /etc/hostapd/hostapd.conf << 'EOF'
interface=wlan0
driver=nl80211
ssid=Bilderrahmen
hw_mode=g
channel=1
ieee80211n=1
wmm_enabled=1
macaddr_acl=0
auth_algs=1
ignore_broadcast_ssid=0
wpa=2
wpa_passphrase=setup1234
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
country_code=DE
EOF

# dnsmasq-Konfiguration (eigene Datei, wird als Prozess gestartet)
cat > /etc/dnsmasq-hotspot.conf << 'EOF'
interface=wlan0
bind-interfaces
dhcp-range=192.168.4.2,192.168.4.20,255.255.255.0,24h
address=/#/192.168.4.1
no-resolv
EOF

# --- [3/4] Bilderrahmen-Services ---
echo "[3/4] Installiere Services..."
cp bilderrahmen-webportal.service /etc/systemd/system/
cp bilderrahmen-frame.service /etc/systemd/system/
cp bilderrahmen-splash.service /etc/systemd/system/
printf 'allowed_users=anybody\nneeds_root_rights=yes\n' > /etc/X11/Xwrapper.config
systemctl daemon-reload

# --- [4/4] Services aktivieren & Aufräumen ---
echo "[4/4] Aktiviere Services..."
# hostapd/dnsmasq NICHT als systemd-Service — webportal.py startet sie direkt
systemctl disable hostapd 2>/dev/null || true
systemctl disable dnsmasq 2>/dev/null || true
systemctl stop hostapd 2>/dev/null || true
systemctl stop dnsmasq 2>/dev/null || true
# Splash-Service deaktivieren falls er noch aktiv ist
systemctl disable bilderrahmen-splash.service 2>/dev/null || true
systemctl stop bilderrahmen-splash.service 2>/dev/null || true
# Splash beim Boot anzeigen
systemctl enable bilderrahmen-splash.service
# Webportal beim Boot starten — es öffnet den Hotspot automatisch
systemctl enable bilderrahmen-webportal.service
# Backup
cp /etc/wpa_supplicant/wpa_supplicant.conf /home/pi/wpa_supplicant.conf.backup 2>/dev/null || true
# Quiet Boot: Boot-Meldungen unterdrücken
CMDLINE="/boot/firmware/cmdline.txt"
[ ! -f "$CMDLINE" ] && CMDLINE="/boot/cmdline.txt"
if [ -f "$CMDLINE" ]; then
    cp "$CMDLINE" "${CMDLINE}.backup"
    CURRENT=$(cat "$CMDLINE" | tr '\n' ' ' | sed 's/  */ /g' \
        | sed 's/ *quiet//g' \
        | sed 's/ *loglevel=[0-9]*//g' \
        | sed 's/ *logo\.nologo//g' \
        | sed 's/ *fbcon=map:[0-9]*//g' \
        | sed 's/ *vt\.global_cursor_default=[0-9]*//g' \
        | sed 's/ *consoleblank=[0-9]*//g' \
        | sed 's/^ *//;s/ *$//')
    echo "$CURRENT quiet loglevel=0 logo.nologo vt.global_cursor_default=0 fbcon=map:2 consoleblank=0" > "$CMDLINE"
    echo "    cmdline.txt aktualisiert"
fi
# config.txt: GPU-Splash (Regenbogen) deaktivieren
CONFIGTXT="/boot/firmware/config.txt"
[ ! -f "$CONFIGTXT" ] && CONFIGTXT="/boot/config.txt"
if [ -f "$CONFIGTXT" ]; then
    if ! grep -q "disable_splash=1" "$CONFIGTXT"; then
        echo "disable_splash=1" >> "$CONFIGTXT"
        echo "    config.txt: disable_splash=1 hinzugefügt"
    fi
fi
# Getty auf tty1 deaktivieren (kein Login-Prompt)
systemctl disable getty@tty1 2>/dev/null || true

echo ""
echo "=== Installation abgeschlossen ==="
echo ""
if [ -f /home/pi/wifi_configured.flag ]; then
    echo "WLAN bereits eingerichtet. Nach Reboot verbindet sich der Pi automatisch."
    echo "Webportal erreichbar unter http://<Pi-IP>:5000"
else
    echo "Nach dem Reboot startet automatisch der Hotspot 'Bilderrahmen'."
    echo "Dann mit dem WLAN 'Bilderrahmen' (Passwort: setup1234) verbinden"
    echo "und http://192.168.4.1:5000 im Browser öffnen."
fi
echo ""
echo "Jetzt neu starten mit: sudo reboot"

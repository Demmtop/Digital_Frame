#!/usr/bin/env bash
# scale_videos.sh — Skaliert alle MP4-Dateien in einem Ordner auf eine
# Zielauflösung herunter (H.264, ohne Audio) und überschreibt die Originale
# unter Beibehaltung des Dateinamens.
#
# Verwendung:
#   ./scale_videos.sh [ORDNER] [BREITExHOEHE]
#
# Beispiele:
#   ./scale_videos.sh /mnt/pictures
#   ./scale_videos.sh /mnt/pictures 1280x720
#   ./scale_videos.sh . 1024x768
#
# Standardziel: 1024x768 (passt auf das Pi-Frame-Display).
# Dateien, deren Breite UND Höhe bereits <= Ziel sind, werden übersprungen.
# Originale werden vor dem Überschreiben nach <name>.bak gesichert; nach
# erfolgreichem Re-Encode wird die .bak-Datei gelöscht. Bricht ffmpeg ab,
# bleibt die .bak liegen und das Original ist unangetastet.

set -euo pipefail

DIR="${1:-.}"
TARGET="${2:-1024x768}"

if [[ ! -d "$DIR" ]]; then
    echo "Ordner nicht gefunden: $DIR" >&2
    exit 1
fi

if [[ ! "$TARGET" =~ ^([0-9]+)x([0-9]+)$ ]]; then
    echo "Ziel muss als BREITExHOEHE angegeben werden, z.B. 1024x768" >&2
    exit 1
fi
TW="${BASH_REMATCH[1]}"
TH="${BASH_REMATCH[2]}"

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "ffmpeg ist nicht installiert. Installiere mit: sudo apt-get install -y ffmpeg" >&2
    exit 1
fi
if ! command -v ffprobe >/dev/null 2>&1; then
    echo "ffprobe ist nicht installiert. Installiere mit: sudo apt-get install -y ffmpeg" >&2
    exit 1
fi

echo "Zielauflösung: ${TW}x${TH}"
echo "Ordner:        $DIR"
echo

shopt -s nullglob nocaseglob
files=("$DIR"/*.mp4)
shopt -u nocaseglob

if (( ${#files[@]} == 0 )); then
    echo "Keine MP4-Dateien gefunden."
    exit 0
fi

count_done=0
count_skipped=0
count_failed=0

for src in "${files[@]}"; do
    name="$(basename "$src")"

    # Quelle vermessen
    dims="$(ffprobe -v error -select_streams v:0 \
                    -show_entries stream=width,height \
                    -of csv=p=0:s=x "$src" || true)"
    if [[ ! "$dims" =~ ^([0-9]+)x([0-9]+)$ ]]; then
        echo "[skip] $name — kein Video-Stream erkannt"
        ((++count_skipped))
        continue
    fi
    sw="${BASH_REMATCH[1]}"
    sh="${BASH_REMATCH[2]}"

    if (( sw <= TW && sh <= TH )); then
        echo "[skip] $name — bereits ${sw}x${sh} (<= Ziel)"
        ((++count_skipped))
        continue
    fi

    echo "[scale] $name (${sw}x${sh} -> max ${TW}x${TH})"

    tmp="${src}.tmp.mp4"
    bak="${src}.bak"

    # Letterbox/Pillarbox in Zielauflösung mit Erhalt des Seitenverhältnisses,
    # gerade Pixelmaße für libx264.
    if ffmpeg -nostdin -hide_banner -loglevel error -y -i "$src" \
              -vf "scale='min(${TW},iw)':'min(${TH},ih)':force_original_aspect_ratio=decrease:flags=lanczos,pad=${TW}:${TH}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30" \
              -c:v libx264 -profile:v high -level 4.0 -preset slow -crf 22 \
              -pix_fmt yuv420p -movflags +faststart \
              -an \
              "$tmp"; then
        mv -- "$src" "$bak"
        mv -- "$tmp" "$src"
        rm -f -- "$bak"
        ((++count_done))
    else
        echo "       FEHLGESCHLAGEN: $name"
        rm -f -- "$tmp"
        ((++count_failed))
    fi
done

echo
echo "Fertig. Skaliert: $count_done, Übersprungen: $count_skipped, Fehlgeschlagen: $count_failed"

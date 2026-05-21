#!/usr/bin/env python3
"""Generiert das Boot-Splash-Bild für den Bilderrahmen."""
from PIL import Image, ImageDraw, ImageFont
import os

WIDTH, HEIGHT = 1920, 1080
BG_COLOR = (0, 0, 0)
TEXT_COLOR = (200, 200, 200)
ACCENT_COLOR = (210, 140, 50)  # Warmes Orange/Gold
TITLE_FONT_SIZE = 56
SUB_FONT_SIZE = 28

img = Image.new("RGB", (WIDTH, HEIGHT), BG_COLOR)
draw = ImageDraw.Draw(img)


def load_original_logo(base_dir):
    """Lädt das originale Pi-Logo und entfernt weißen Hintergrund."""
    for path in [
        "/home/pi/pi_logo_original.png",
        os.path.join(base_dir, "pi_logo_original.png"),
    ]:
        if not os.path.exists(path):
            continue
        try:
            logo_src = Image.open(path).convert("RGBA")
            pixels = logo_src.getdata()
            cleaned = []
            for px in pixels:
                if px[0] > 240 and px[1] > 240 and px[2] > 240:
                    cleaned.append((0, 0, 0, 0))
                else:
                    cleaned.append(px)
            logo_src.putdata(cleaned)
            return logo_src
        except OSError:
            continue
    return None


# Fonts laden
def load_font(size):
    for path in [
        "/usr/share/fonts/truetype/lato/Lato-Light.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


font_main = load_font(TITLE_FONT_SIZE)
font_sub = load_font(SUB_FONT_SIZE)

base_dir = os.path.dirname(os.path.abspath(__file__))
logo = load_original_logo(base_dir)

# Original-Logo einblenden (oberhalb des Textes)
if logo:
    lw, lh = logo.size
    target_h = 120
    resized_logo = logo.resize((int(lw * target_h / lh), target_h), Image.LANCZOS)
    logo_x = WIDTH // 2 - resized_logo.size[0] // 2
    logo_y = HEIGHT // 2 - 200
    img.paste(resized_logo, (logo_x, logo_y), resized_logo)

# Dekorative Linie oben
line_y = HEIGHT // 2 + 10
line_width = 300
draw.line(
    [(WIDTH // 2 - line_width, line_y), (WIDTH // 2 + line_width, line_y)],
    fill=ACCENT_COLOR, width=1
)

# Haupttext
text = "BILDERRAHMEN"
bbox = draw.textbbox((0, 0), text, font=font_main)
tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
text_y = HEIGHT // 2 + 30
draw.text(
    ((WIDTH - tw) // 2, text_y),
    text, fill=TEXT_COLOR, font=font_main
)

# Dekorative Linie unten
line_y2 = text_y + th + 20
draw.line(
    [(WIDTH // 2 - line_width, line_y2), (WIDTH // 2 + line_width, line_y2)],
    fill=ACCENT_COLOR, width=1
)

# Untertitel
sub = "startet …"
bbox_s = draw.textbbox((0, 0), sub, font=font_sub)
sw = bbox_s[2] - bbox_s[0]
draw.text(
    ((WIDTH - sw) // 2, line_y2 + 30),
    sub, fill=(120, 120, 120), font=font_sub
)

out_files = [
    os.path.join(base_dir, "splash.png"),
    os.path.join(base_dir, "splash_original_logo.png"),
]

for out in out_files:
    img.save(out, "PNG")
    print(f"Splash gespeichert: {out} ({os.path.getsize(out)} bytes)")

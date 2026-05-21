# -*- coding: utf-8 -*-
from PIL import ImageTk, Image, ImageFont, ImageDraw
from PIL.ExifTags import TAGS
from tkinter import Tk, Label
import os
import time
import threading
import logging
import logging.handlers
import random
import json
from datetime import timedelta, datetime
import subprocess

#logging.basicConfig(filename=/home/pi/frame_logging.log, level=logging.INFO,
#                    format='%(asctime)s (%(threadName)-2s) %(message)s',)
fileHandler = logging.handlers.TimedRotatingFileHandler("/home/pi/frame_logging.log", when="midnight", interval=1, backupCount=5)
logFormatter = logging.Formatter("%(asctime)s [%(threadName)-12.12s] [%(levelname)-5.5s]  %(message)s")
fileHandler.setFormatter(logFormatter)

rootLogger = logging.getLogger()
rootLogger.setLevel(logging.ERROR)
rootLogger.addHandler(fileHandler)

FRAME_CONFIG_FILE = "/home/pi/frame_config.json"
DEFAULT_INTERVAL = 45
DEFAULT_OFF_TIME = "23:00:00"
DEFAULT_ON_TIME = "07:30:00"
DEFAULT_SHOW_IMAGE_DATE = True
SPLASH_TITLE_FONT_SIZE = 56
INTERVAL = DEFAULT_INTERVAL
IS_STOP = 0
DISPLAY_CONDITION = threading.Condition()
PLAY_OR_STOP_EVENT = threading.Event()
FILE_INDEX = -1
SCREEN_WIDTH = 0
SCREEN_HEIGHT = 0
ORG_FILES = list()
FILES = list()
FILES_LOCK = threading.Lock()
DISPLAY_REQUEST_ID = 0
DISPLAY_REQUEST_LOCK = threading.Lock()
RELOAD_DATETIME = datetime.combine((datetime.now().date() + timedelta(days=1)), datetime.min.time())
TIME_FORMAT = '%H:%M:%S'
OFF_TIME = datetime.strptime(DEFAULT_OFF_TIME, TIME_FORMAT).time()
ON_TIME = datetime.strptime(DEFAULT_ON_TIME, TIME_FORMAT).time()
SHOW_IMAGE_DATE = DEFAULT_SHOW_IMAGE_DATE
DISPLAY_STATE = 1


def configure_x11_display_power():
    """Deaktiviert X11 DPMS und Screensaver sowie Kernel-Framebuffer-Blanking."""
    # Debug-Flag schreiben
    with open('/tmp/configure_x11_display_power.debug', 'a') as f:
        f.write(f"[{datetime.now()}] configure_x11_display_power() called\n")

    logging.info('===== configure_x11_display_power() CALLED =====')

    # Kernel-Framebuffer-Konsolen-Blanking deaktivieren (wirkt auch ohne X11
    # bzw. wenn X11-DPMS bereits aus ist, da der fbcon-Treiber HDMI nach
    # consoleblank Sekunden ausschaltet — Standard 600 s).
    try:
        import glob
        for fb in glob.glob('/sys/class/graphics/fb*/blank'):
            try:
                with open(fb, 'w') as f:
                    f.write('0')
                logging.info('Unblanked framebuffer: %s', fb)
            except OSError as exc:
                logging.debug('Could not unblank %s: %s', fb, exc)
    except Exception as exc:  # noqa: BLE001
        logging.debug('Framebuffer unblank skipped: %s', exc)

    try:
        subprocess.run(['setterm', '--blank', '0', '--powerdown', '0',
                        '--powersave', 'off'],
                       stdout=open('/dev/tty1', 'wb', buffering=0),
                       stderr=subprocess.DEVNULL, timeout=5, check=False)
        logging.info('setterm: console blanking disabled')
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.debug('setterm failed: %s', exc)

    # Versuche xset (X11-Screensaver/DPMS)
    commands = [
        ['xset', 's', 'off'],
        ['xset', '-dpms'],
        ['xset', 's', 'noblank'],
        ['xset', 'dpms', 'force', 'on'],
    ]
    xset_ok = False
    for command in commands:
        try:
            result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=5, env=os.environ)
            logging.info('xset command succeeded: %s', ' '.join(command))
            with open('/tmp/configure_x11_display_power.debug', 'a') as f:
                f.write(f"  [OK] {' '.join(command)}\n")
            xset_ok = True
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            logging.debug('xset command failed (%s): %s', ' '.join(command), exc)
            with open('/tmp/configure_x11_display_power.debug', 'a') as f:
                f.write(f"  [FAIL] {' '.join(command)}: {exc}\n")
    
    if xset_ok:
        logging.info('X11 display power configured successfully')
        with open('/tmp/configure_x11_display_power.debug', 'a') as f:
            f.write(f"  SUCCESS: xset commands worked\n")
    else:
        logging.warning('xset commands failed or not available; trying vcgencmd fallback')
        with open('/tmp/configure_x11_display_power.debug', 'a') as f:
            f.write(f"  FALLBACK: trying vcgencmd\n")
        # Fallback: erzwinge display_power 1 direkt
        try:
            subprocess.run(['vcgencmd', 'display_power', '1'], check=True, capture_output=True, timeout=5)
            logging.info('vcgencmd display_power 1 executed')
            with open('/tmp/configure_x11_display_power.debug', 'a') as f:
                f.write(f"  [OK] vcgencmd display_power 1\n")
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            logging.warning('vcgencmd display_power fallback also failed: %s', exc)
            with open('/tmp/configure_x11_display_power.debug', 'a') as f:
                f.write(f"  [FAIL] vcgencmd: {exc}\n")


def parse_config_time(value, fallback):
    if not value:
        return datetime.strptime(fallback, TIME_FORMAT).time()
    try:
        return datetime.strptime(value, TIME_FORMAT).time()
    except ValueError:
        try:
            return datetime.strptime(value, '%H:%M').time()
        except ValueError:
            logging.warning('Invalid time in frame config: %s', value)
            return datetime.strptime(fallback, TIME_FORMAT).time()


def load_frame_config():
    global INTERVAL, OFF_TIME, ON_TIME, SHOW_IMAGE_DATE

    config = {}
    if os.path.exists(FRAME_CONFIG_FILE):
        try:
            with open(FRAME_CONFIG_FILE, 'r') as f:
                config = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            logging.warning('Could not load frame config: %s', exc)

    interval = config.get('interval', DEFAULT_INTERVAL)
    try:
        interval = int(interval)
        if interval <= 0:
            raise ValueError()
    except (TypeError, ValueError):
        logging.warning('Invalid interval in frame config: %s', interval)
        interval = DEFAULT_INTERVAL

    INTERVAL = interval
    OFF_TIME = parse_config_time(config.get('off_time'), DEFAULT_OFF_TIME)
    ON_TIME = parse_config_time(config.get('on_time'), DEFAULT_ON_TIME)
    SHOW_IMAGE_DATE = bool(config.get('show_image_date', DEFAULT_SHOW_IMAGE_DATE))


def next_display_request_id():
    global DISPLAY_REQUEST_ID
    with DISPLAY_REQUEST_LOCK:
        DISPLAY_REQUEST_ID += 1
        return DISPLAY_REQUEST_ID


def is_active_display_request(request_id):
    with DISPLAY_REQUEST_LOCK:
        return request_id == DISPLAY_REQUEST_ID


def set_panel_image(panel, photo, clear_text=False):
    def _update():
        if clear_text:
            panel.configure(image=photo, text="")
        else:
            panel.configure(image=photo)
        panel.image = photo

    panel.after(0, _update)

def displayScheduler():
    """Background-Thread: schaltet Display zu OFF_TIME aus und zu ON_TIME ein."""
    global DISPLAY_STATE
    logging.info('Starting displayScheduler thread')
    while True:
        now = datetime.now()
        off_dt = datetime.combine(now.date(), OFF_TIME)
        on_dt = datetime.combine(now.date(), ON_TIME)

        # Nächste zukünftige Events sammeln
        events = []
        if now < off_dt:
            events.append(('off', off_dt))
        if now < on_dt:
            events.append(('on', on_dt))

        # Keine Events mehr heute -> morgen planen
        if not events:
            tomorrow = now.date() + timedelta(days=1)
            events.append(('off', datetime.combine(tomorrow, OFF_TIME)))
            events.append(('on', datetime.combine(tomorrow, ON_TIME)))

        events.sort(key=lambda e: e[1])
        action, event_time = events[0]

        sleep_seconds = (event_time - datetime.now()).total_seconds()
        if sleep_seconds > 0:
            logging.info('displayScheduler: next=%s at %s (sleep %.0fs)', action, event_time, sleep_seconds)
            time.sleep(sleep_seconds)

        if action == 'off' and DISPLAY_STATE == 1:
            DISPLAY_STATE = 0
            logging.info('Display power off')
            set_display_power(False)
        elif action == 'on' and DISPLAY_STATE == 0:
            DISPLAY_STATE = 1
            logging.info('Display power on')
            set_display_power(True)
            configure_x11_display_power()


def _get_xrandr_outputs(env):
    """Liefert Liste verbundener xrandr-Outputs (z.B. ['HDMI-1'])."""
    try:
        result = subprocess.run(['xrandr', '--query'], check=True,
                                capture_output=True, text=True,
                                timeout=5, env=env)
    except (OSError, subprocess.CalledProcessError,
            subprocess.TimeoutExpired) as exc:
        logging.warning('xrandr --query failed: %s', exc)
        return []

    outputs = []
    for line in result.stdout.splitlines():
        # Format: "HDMI-1 connected primary 1920x1080+0+0 ..."
        parts = line.split()
        if len(parts) >= 2 and parts[1] == 'connected':
            outputs.append(parts[0])
    logging.info('xrandr connected outputs: %s', outputs)
    return outputs


def _drm_set_dpms(state):
    """Schaltet DPMS direkt über DRM sysfs (umgeht X11).

    state: 'on' oder 'off'.
    """
    import glob
    value = 'On' if state == 'on' else 'Off'
    paths = glob.glob('/sys/class/drm/card*-HDMI-*/dpms')
    ok = False
    for p in paths:
        try:
            with open(p, 'w') as f:
                f.write(value)
            logging.info('DRM DPMS %s via %s', value, p)
            ok = True
        except OSError as exc:
            logging.debug('Could not set DRM DPMS %s: %s', p, exc)
    return ok


def set_display_power(on):
    """Schaltet HDMI/Display ein bzw. aus.

    Unser Xorg startet mit `-dpms` (DPMS-Extension deaktiviert), daher
    bringt `xset dpms force off` nichts. Stattdessen den Output per
    `xrandr --output <name> --off|--auto` direkt am Treiber abschalten.
    Zusätzliche Fallbacks: DRM-sysfs-DPMS, Framebuffer-Blank, vcgencmd.
    """
    env = os.environ.copy()
    env.setdefault('DISPLAY', ':0')

    success = False

    # 1) Primär: xrandr --output --off / --auto
    outputs = _get_xrandr_outputs(env)
    for output in outputs:
        cmd = ['xrandr', '--output', output,
               '--auto' if on else '--off']
        try:
            subprocess.run(cmd, check=True, capture_output=True,
                           text=True, timeout=10, env=env)
            logging.info('set_display_power: %s', ' '.join(cmd))
            success = True
        except (OSError, subprocess.CalledProcessError,
                subprocess.TimeoutExpired) as exc:
            logging.warning('xrandr %s failed: %s', ' '.join(cmd), exc)

    # 2) Fallback / Zusatz: DRM sysfs DPMS (wirkt auch ohne X)
    if _drm_set_dpms('on' if on else 'off'):
        success = True

    # 3) Fallback: vcgencmd (alte Pi-Firmware ohne KMS)
    try:
        subprocess.run(['vcgencmd', 'display_power', '1' if on else '0'],
                       check=False, capture_output=True, timeout=5)
        logging.info('set_display_power: vcgencmd display_power %s',
                     '1' if on else '0')
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.debug('vcgencmd fallback failed: %s', exc)

    # 4) Framebuffer blank/unblank
    try:
        import glob
        for fb in glob.glob('/sys/class/graphics/fb*/blank'):
            try:
                with open(fb, 'w') as f:
                    f.write('1' if not on else '0')
                logging.info('Framebuffer %s -> %s', fb,
                             '1' if not on else '0')
            except OSError as exc:
                logging.debug('Framebuffer write %s failed: %s', fb, exc)
    except Exception as exc:  # noqa: BLE001
        logging.debug('Framebuffer step skipped: %s', exc)

    return success


def initPanel(tkRoot):
    logging.info('Initializing panel...')
    tkRoot.attributes("-fullscreen", True)
    panel = Label(tkRoot, bg="black")
    panel.pack(side="bottom", fill="both", expand="yes")

    # Animations-Flag, kann von displayImageByFileName abgeschaltet werden
    panel._animating = True

    global SCREEN_WIDTH, SCREEN_HEIGHT
    SCREEN_WIDTH = tkRoot.winfo_screenwidth()
    SCREEN_HEIGHT = tkRoot.winfo_screenheight()

    # Splash-Frames im Boot-Splash-Stil vorab erzeugen (4 Frames für Punkt-Animation)
    w = SCREEN_WIDTH if SCREEN_WIDTH > 0 else 1920
    h = SCREEN_HEIGHT if SCREEN_HEIGHT > 0 else 1080

    title_font = None
    for path in ["/usr/share/fonts/truetype/lato/Lato-Light.ttf",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
        try:
            title_font = ImageFont.truetype(path, SPLASH_TITLE_FONT_SIZE)
            break
        except OSError:
            continue
    if not title_font:
        title_font = ImageFont.load_default()

    sub_font = None
    for path in ["/usr/share/fonts/truetype/lato/Lato-Light.ttf",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]:
        try:
            sub_font = ImageFont.truetype(path, 28)
            break
        except OSError:
            continue
    if not sub_font:
        sub_font = ImageFont.load_default()

    # Original Pi-Logo laden
    pi_logo = None
    try:
        logo_src = Image.open("/home/pi/pi_logo_original.png").convert("RGBA")
        # Weißen Hintergrund durch Transparent ersetzen
        datas = logo_src.getdata()
        new_data = []
        for item in datas:
            if item[0] > 240 and item[1] > 240 and item[2] > 240:
                new_data.append((0, 0, 0, 0))
            else:
                new_data.append(item)
        logo_src.putdata(new_data)
        # Auf 120px Höhe skalieren
        lw, lh = logo_src.size
        target_h = 120
        pi_logo = logo_src.resize((int(lw * target_h / lh), target_h), Image.LANCZOS)
    except Exception:
        pi_logo = None

    splash_frames = []
    for dots in ["", ".", "..", "..."]:
        img = Image.new("RGB", (w, h), (0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Layout-Positionen berechnen
        title = "BILDERRAHMEN"
        bbox = draw.textbbox((0, 0), title, font=title_font)
        title_w = bbox[2] - bbox[0]
        title_h = bbox[3] - bbox[1]
        title_y = h // 2 - 10
        title_x = (w - title_w) // 2

        # Himbeere/Logo zentriert über dem Titel
        raspberry_cy = title_y - 80
        if pi_logo:
            lw, lh = pi_logo.size
            img.paste(pi_logo, (w // 2 - lw // 2, raspberry_cy - lh // 2), pi_logo)

        # Goldene Linie über dem Titel
        line_margin = 20
        line_x1 = title_x - line_margin
        line_x2 = title_x + title_w + line_margin
        draw.line([line_x1, title_y - 18, line_x2, title_y - 18], fill=(180, 140, 50), width=1)

        # Titel zeichnen
        draw.text((title_x, title_y), title, fill=(200, 200, 200), font=title_font)

        # Goldene Linie unter dem Titel
        actual_bbox = draw.textbbox((title_x, title_y), title, font=title_font)
        line_bot_y = actual_bbox[3] + 18
        draw.line([line_x1, line_bot_y, line_x2, line_bot_y], fill=(200, 160, 60), width=1)

        # Untertitel "Lade Bilder..."
        subtitle = "Lade Bilder" + dots
        bbox = draw.textbbox((0, 0), subtitle, font=sub_font)
        sx = (w - (bbox[2] - bbox[0])) // 2
        sy = line_bot_y + 20
        draw.text((sx, sy), subtitle, fill=(150, 150, 150), font=sub_font)

        splash_frames.append(ImageTk.PhotoImage(img))

    def _animate(step=0):
        if not getattr(panel, "_animating", False):
            return
        frame = splash_frames[step % 4]
        panel.configure(image=frame)
        panel.image = frame
        panel.after(500, lambda: _animate(step + 1))

    _animate()
    return panel

def getPhotoImageByName(fileName):
    image = Image.open(fileName)
    exifdata = image.getexif()
    logging.info("Exif: {}".format(exifdata.get(0x0112)))

    if exifdata.get(0x0112) == 3:
       image=image.rotate(angle=180, expand=True)
    elif exifdata.get(0x0112) == 6:
       image=image.rotate(angle=270, expand=True)
    elif exifdata.get(0x0112) == 8:
       image=image.rotate(angle=90, expand=True)
       
    newSize = calculateImageSize(image)
    imageAfterResize = image.resize(newSize, Image.ANTIALIAS)
    #return getPhotoImage(image, newSize)
    return imageAfterResize


def calculateImageSize(image):
    imageWidth, imageHeight = image.size
    logging.info('Screen: {}x{}'.format(SCREEN_WIDTH,SCREEN_HEIGHT))
    logging.info('Image ({}): {}x{}'.format(image, imageWidth, imageHeight))
    if imageWidth > SCREEN_WIDTH or imageHeight > SCREEN_HEIGHT:
        logging.info('Scale image.')
        ratio = 0
        if imageWidth >= imageHeight:
            logging.info('Querformat')
            ratio = float(SCREEN_WIDTH)/float(imageWidth)
        else:
            logging.info('Hochformat')
            ratio = float(SCREEN_HEIGHT)/float(imageHeight)
    else:
        ratio = float(SCREEN_HEIGHT)/float(imageHeight)

    imageWidth = imageWidth*ratio
    imageHeight = imageHeight*ratio
    logging.info('Image new size: {}x{}'.format(imageWidth, imageHeight))
    return (int(imageWidth), int(imageHeight))


def getPhotoImage(image, newSize):
    imageAfterResize = image.resize(newSize, Image.ANTIALIAS)
    photoImage = ImageTk.PhotoImage(imageAfterResize)
    return photoImage

def getFiles():
    global ORG_FILES
    ORG_FILES = list()
    directory = '/mnt/pictures'
    current_date = datetime.now()
    dirExist = os.path.exists('/mnt/pictures/'+current_date.strftime("%d-%m"))
    
    if(dirExist):
       directory = '/mnt/pictures/'+current_date.strftime("%d-%m")

    logging.info("Suchverzeichis: "+directory)

    for root, dirs, files in os.walk(directory):
        for file in files:
            ORG_FILES.append(os.path.join(root, file))

def reloadImages():
   logging.info("Reload images")
   getFiles()
   global FILES, FILE_INDEX, RELOAD_DATETIME
   with FILES_LOCK:
       FILES = random.sample(ORG_FILES, len(ORG_FILES))
       FILE_INDEX = -1
       RELOAD_DATETIME = datetime.combine((datetime.now().date() + timedelta(days=1)), datetime.min.time())
   logging.info("Reloadtime: "+RELOAD_DATETIME.strftime("%d/%m/%Y %H:%M:%S"))

def createThread(panel):
    displayProcess = threading.Thread(name='DisplayImageProcess',
                                      target=displayImageProcess,
                                      args=(DISPLAY_CONDITION, panel,))
    controlProcess = threading.Thread(name='ControlDisplayByTime',
                                      target=controlDisplayByTime,
                                      args=(DISPLAY_CONDITION,))
    schedulerProcess = threading.Thread(name='DisplayScheduler',
                                        target=displayScheduler,
                                        daemon=True)
    initProcess = threading.Thread(name='InitialImageLoad',
                                   target=loadInitialImages,
                                   args=(DISPLAY_CONDITION,),
                                   daemon=True)
    PLAY_OR_STOP_EVENT.set()
    displayProcess.start()
    schedulerProcess.start()
    initProcess.start()
    time.sleep(1)
    controlProcess.start()


def loadInitialImages(cond):
    logging.info('Starting initial image load')
    reloadImages()
    with FILES_LOCK:
        has_files = len(FILES) > 0
    if not has_files:
        logging.warning('No images found after initial load')
        return
    with cond:
        logging.info('Initial images loaded, triggering first display')
        cond.notify_all()


def displayImageProcess(cond, panel):
    logging.info('Starting displayImageProcess thread')
    while True:
        with cond:
            cond.wait()
        logging.info('Received notify to display image...')
        oneFile = getNextFileName()
        if not oneFile:
            logging.warning('No image available to display')
            continue
        try:
            fileDate = get_image_creation_datetime(oneFile)
            request_id = next_display_request_id()
            worker = threading.Thread(target=displayImageByFileName, args=(oneFile, panel, fileDate, request_id), daemon=True)
            worker.start()
        except:
            logging.warning("Problem with image: " + oneFile)

def getNextFileName():
    global FILE_INDEX, FILES, RELOAD_DATETIME
    current_date = datetime.now()
    logging.info("Call: getNextFileName()")

    if RELOAD_DATETIME.timestamp() < current_date.timestamp():
        reloadImages()

    with FILES_LOCK:
        fileSize = len(FILES)
        logging.info("FILE_INDEX: {}, fileSize: {}".format(FILE_INDEX, fileSize))

        if fileSize == 0:
            return None

        if FILE_INDEX < (fileSize - 1):
            FILE_INDEX += 1
        else:
            FILE_INDEX = 0

        logging.info("{} / {}".format(FILE_INDEX , fileSize))
        return FILES[FILE_INDEX]


def getPreviousFileName():
    with FILES_LOCK:
        fileSize = len(FILES)
        if fileSize > 0:
            global FILE_INDEX
            if FILE_INDEX == -1 or FILE_INDEX == 0:
                FILE_INDEX = fileSize - 1
            else:
                FILE_INDEX = FILE_INDEX - 1
            return FILES[FILE_INDEX]
    return None


def displayImageByFileName(pictureName, panel, fileDate=None, request_id=None):
    fadding = False

    if request_id is None:
        request_id = next_display_request_id()

    pil_img = getPhotoImageByName(pictureName)
    if not is_active_display_request(request_id):
        logging.info('Skip outdated image before display: %s', pictureName)
        return

    # Fullscreen-Background erzeugen und Bild zentriert darauf pasten,
    # damit Overlay immer relativ zum Display (SCREEN_WIDTH/HEIGHT) positioniert wird.
    screen_w = SCREEN_WIDTH
    screen_h = SCREEN_HEIGHT

    if screen_w == 0 or screen_h == 0:
        # Fallback: benutze Bildgröße, falls Screen noch nicht initialisiert
        screen_w, screen_h = pil_img.size

    screen_base = Image.new('RGBA', (screen_w, screen_h), (0, 0, 0, 255))
    img_w, img_h = pil_img.size
    paste_x = (screen_w - img_w) // 2
    paste_y = (screen_h - img_h) // 2
    screen_base.paste(pil_img, (paste_x, paste_y))

    if fadding:
       # Crossfade: führe die Animation im Main-Thread via panel.after() aus
        # Dauer in Sekunden (anpassen): z.B. 2.0 für flüssige mehrere Sekunden
        CROSSFADE_DURATION = 1.0
        steps = 20  # glattere Bewegung
        step_delay = float(CROSSFADE_DURATION) / float(steps)  # Sekunden pro Schritt

        prev = getattr(panel, "_last_image_pil", None)
        next_rgba = screen_base.convert('RGBA').resize((screen_w, screen_h))

        if prev is None:
            # sofort anzeigen, kein Crossfade nötig
            photo = ImageTk.PhotoImage(next_rgba.convert('RGB'))
            set_panel_image(panel, photo, clear_text=True)
            panel._last_image_pil = screen_base.copy()
        else:
            # prev im richtigen Format / Größe
            prev_rgba = prev.convert('RGBA').resize((screen_w, screen_h))

            # Fade-Index starten (wird im Mainloop ausgeführt)
            def _fade_step(i):
                if not is_active_display_request(request_id):
                    return
                # i von 1..steps
                a = float(i) / float(steps)
                blended = Image.blend(prev_rgba, next_rgba, a)
                photo = ImageTk.PhotoImage(blended.convert('RGB'))
                set_panel_image(panel, photo, clear_text=True)
                if i < steps:
                    panel.after(int(step_delay * 1000), lambda: _fade_step(i + 1))
                else:
                    # Ende: setze last image
                    panel._last_image_pil = screen_base.copy()

            # starte Fade im Main-Thread
            panel.after(0, lambda: _fade_step(1))
    else:
        # sofort das Fullscreen-Bild anzeigen (ohne Overlay)
        initial_photo = ImageTk.PhotoImage(screen_base.convert('RGB'))

        def _show_initial_image():
            if not is_active_display_request(request_id):
                return
            if getattr(panel, "_animating", False):
                panel._animating = False
            panel.configure(image=initial_photo)
            panel.image = initial_photo

        panel.after(0, _show_initial_image)

    
    logging.info("Displaying image: {}".format(pictureName))
     # Warte erste Hälfte INTERVAL (kein Overlay)
    half = max(0.1, float(INTERVAL) / 2.0)
    logging.info("Waiting for {} seconds before showing overlay...".format(half))
    end_time = time.time() + half
    while time.time() < end_time:
        if not is_active_display_request(request_id):
            logging.info('Abort outdated overlay wait for %s', pictureName)
            return
        time.sleep(min(0.1, end_time - time.time()))
    logging.info("Preparing overlay for image: {}".format(pictureName))

    # Overlay-Text vorbereiten
    if fileDate:
        try:
            text = fileDate.strftime('%d.%m.%Y')
        except Exception:
            text = str(fileDate)
    else:
        text = ""  # wenn kein Datum, nichts anzeigen

    logging.info("Overlay text: '{}'".format(text))

    if not text:
        return

    if not SHOW_IMAGE_DATE:
        return

    # Schrift (Fallback auf default)
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 15)
    except Exception:
        font = ImageFont.load_default()

    # Fade-Parameter
    steps = 10
    step_delay = 0.05

    base_rgba = screen_base.convert('RGBA')
    width, height = base_rgba.size
    logging.info("Image size for overlay: {}x{}".format(width, height))
    padding = int(0.02 * width)  # 2% padding

    for i in range(1, steps + 1):
        if not is_active_display_request(request_id):
            logging.info('Abort outdated overlay fade for %s', pictureName)
            return
        alpha = int(255 * (float(i) / steps))
        # Overlay mit transparentem Hintergrund
        overlay = Image.new('RGBA', base_rgba.size, (255,255,255,0))
        draw = ImageDraw.Draw(overlay)
        text_size = draw.textsize(text, font=font)
        x = width - text_size[0] - padding
        y = height - text_size[1] - padding
        # Kein Rechteck - stattdessen dezenter Schatten / Outline für bessere Lesbarkeit
        shadow_alpha = int(alpha * 0.6)
        shadow_color = (0, 0, 0, shadow_alpha)
        # mehrere leichte Versätze für einen weichen Schatten
        for dx, dy in ((1,1),(1,0),(0,1),(2,2)):
            draw.text((x+dx, y+dy), text, font=font, fill=shadow_color)
        # Haupttext (weiß) mit aktuellem Alpha
        draw.text((x, y), text, font=font, fill=(255,255,255, alpha))
        composed = Image.alpha_composite(base_rgba, overlay)
        photo = ImageTk.PhotoImage(composed)
        set_panel_image(panel, photo)
        time.sleep(step_delay)


def controlDisplayByTime(cond):
    logging.info('Starting controlDisplayByTime thread...')
    # stabiler Zeitplan, verhindert Drift
    next_time = time.time()
    while True:
        # berechne nächsten Ausführungszeitpunkt
        next_time += INTERVAL
        # Schlaf bis zu diesem Zeitpunkt (falls im Rückstand, setze neu)
        sleep_for = next_time - time.time()
        if sleep_for > 0:
            time.sleep(sleep_for)
        else:
            # falls wir zu spät sind, setze nächsten Zeitpunkt neu auf jetzt + INTERVAL
            next_time = time.time()
        PLAY_OR_STOP_EVENT.wait()
        with cond:
            logging.info('Send display image notify...')
            cond.notify_all()

# ...existing code...
def get_image_creation_datetime(file_path):
    """
    Liefert ein datetime-Objekt mit dem Erstelldatum des Bildes.
    Prüft EXIF-Felder DateTimeOriginal, DateTimeDigitized, DateTime (Reihenfolge).
    Falls kein EXIF-Datum vorhanden ist, fällt die Funktion auf Dateisystem-Zeit (mtime) zurück.
    Gibt None zurück bei Fehlern.
    """
    try:
        img = Image.open(file_path)
        exif = img.getexif()
        if exif:
            # Prüfreihenfolge: DateTimeOriginal (36867), DateTimeDigitized (36868), DateTime (306)
            for tag_id in (36867, 36868, 306):
                val = exif.get(tag_id)
                if val:
                    # typischer Format: "YYYY:MM:DD HH:MM:SS"
                    try:
                        return datetime.strptime(val, '%Y:%m:%d %H:%M:%S')
                    except Exception:
                        # falls Format abweicht, weitersuchen
                        logging.debug("Unparsable EXIF date '%s' in %s (tag %s)", val, file_path, tag_id)
        # Fallback auf Dateisystem-Zeit (mtime)
        try:
            mtime = os.path.getmtime(file_path)
            return datetime.fromtimestamp(mtime)
        except Exception as e:
            logging.warning("Kann Dateisystem-Zeit nicht lesen: %s", e)
            return None
    except Exception as e:
        logging.warning("Fehler beim Einlesen der Bilddatei '%s': %s", file_path, e)
        return None
# ...existing code...       


def manualPageTurning(event):
    x = event.x
    labelCellWidth = SCREEN_WIDTH / 3
    if x > 0 and x < labelCellWidth:
        logging.debug("Clicked at left of image")
        stopDisplayImage()
        oneFile = getPreviousFileName()
        if oneFile:
            displayImageByFileName(oneFile, event.widget, request_id=next_display_request_id())
    elif x > labelCellWidth and x < labelCellWidth * 2:
        logging.debug("Clicked at mid of image")
        if PLAY_OR_STOP_EVENT.is_Set():
            PLAY_OR_STOP_EVENT.clear()
        else:
            logging.debug('Restore display image...')
            PLAY_OR_STOP_EVENT.set()
    elif x > labelCellWidth * 2 and x < labelCellWidth * 3:
        logging.debug("Clicked at right of image")
        stopDisplayImage()
        oneFile = getNextFileName()
        if oneFile:
            displayImageByFileName(oneFile, event.widget, request_id=next_display_request_id())


def stopDisplayImage():
    if PLAY_OR_STOP_EVENT.is_Set():
        logging.info('Stopping display image...')
        PLAY_OR_STOP_EVENT.clear()


if __name__ == '__main__':
    load_frame_config()
    tkRoot = Tk()
    configure_x11_display_power()
    panel = initPanel(tkRoot)
    tkRoot.update_idletasks()
    tkRoot.update()
    panel.config(cursor='none')
    panel.bind("<Button-1>", manualPageTurning)
    createThread(panel)
    tkRoot.mainloop()
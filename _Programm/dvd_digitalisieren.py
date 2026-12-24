#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""DVD-Digitalisierung für Camcorder-DVDs, ohne Internet und ohne Zusatzprogramme außer ffmpeg.

Ablauf je Disc:
 1. Die Disc wird erkannt, das Lesen beginnt sofort, und währenddessen wird nach dem Namen gefragt.
 2. Die MP4 entsteht gleichzeitig mit dem Lesen (DVD-Video), sodass sie kurz nach dem Auswerfen fertig ist.
 3. MP4 und Originaldateien kommen nach "Output/<Jahr>/<Jahr> <Name> (Video)".
 4. Wurde eine Disc nur mit Lücken gelesen, kann man sie reinigen und noch einmal einlegen; ist das Ergebnis besser,
    ersetzt es die alte Fassung. Sonst wird nichts mit früheren Discs verglichen.
Mehrere angeschlossene Laufwerke werden parallel genutzt.
USB-Sticks, externe Platten und Ordner mit einer oder mehreren Aufnahmen liest usb_einlesen.py ein.

Gestartet wird es über "DVD digitalisieren.command"; das installiert beim ersten Mal, was fehlt.

Aufbau dieser Datei, von oben nach unten:
 - Einstellungen, Anzeige, Meldungen und Fehlercodes
 - Laufwerk: Disc erkennen, hängendes Laufwerk neu starten, auswerfen
 - Ablage im Ordner Output
 - DVD-Struktur und Zeitstempel (PSFix), Umwandeln mit ffmpeg
 - Lesen: Kratzer überspringen (sicher_lesen), direkt am Mac vorbei (Direktleser), nicht finalisierte Discs
 - Ablauf je Disc (disc_bearbeiten), Rückseiten und bessere Fassungen
 - Daten-Discs mit Fotos und Videos (daten_disc), Hauptprogramm (main)

Technik: Camcorder-DVDs beginnen in jeder Zelle (alle ca. 15 bis 20 Sekunden) mit der
Zeitzählung wieder bei null. PSFix verschiebt jede Zelle exakt auf ihre Position laut
IFO-Datei; dadurch stimmen Länge, Kapitel und Lippensynchronität auf das Bild genau.
"""
import csv, fcntl, glob, hashlib, json, os, plistlib, re, select, shutil, struct, subprocess, sys, threading, time
import alte_aufnahmen

BASIS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # der Ordner, in dem das Programm liegt
ROOT = os.path.join(BASIS, "Protokolle")                        # Protokolle, Listen und Zwischenstände
ZIEL_DIR = os.path.join(BASIS, "Output")                        # hier landen die fertigen Dateien
# MP4: H.264 mit 50 Vollbildern/s, leichte Rauschminderung, AAC-Ton. CRF kleiner = besser und größer.
# Seit 2026-12-21 "faster" mit CRF 22 statt "veryfast" mit CRF 21: Test mit 112 s VOB ergab gleiche Größe (46,9 statt
# 47,6 MB) bei besserer Qualität (VMAF 88,9 statt 86,9); 9 s statt 7 s, also weit schneller als das Laufwerk liest.
VIDEO = ["-c:v", "libx264", "-preset", "faster", "-crf", "22", "-pix_fmt", "yuv420p"]
# Hardware-Kodierer des Macs für alles andere, was erst nach dem Lesen umgewandelt wird (Daten-Discs, DVD-VR, einzelne
# Videos auf USB-Sticks).
# Messung 2026-12-24 (M4, erzeugtes PAL-Video mit Rauschen): 18,4-fache statt 11,5-fache Echtzeit, VMAF 94,4 statt 91,1,
# Dateien ca. 24 % größer. DVD-Video bleibt bei VIDEO: Dort bremst das Laufwerk, und Vorder- und Rückseite passen nur
# zusammen, wenn beide gleich kodiert sind. Seit 2026-12-24 nutzen auch VOB vom USB-Stick VIDEO: Bei drei echten
# Videokassetten waren die Dateien damit 22 bis 45 % kleiner (SSIM höchstens 0,007 niedriger); mit HARDWARE waren die MP4
# wegen des Bandrauschens größer als die VOB
HARDWARE = ["-c:v", "h264_videotoolbox", "-q:v", "60", "-pix_fmt", "yuv420p"]
FILTER = "bwdif=mode=send_field:parity=auto:deint=all,hqdn3d=1.5:1.5:4:4"
AUDIO = ["-af", "aresample=async=1:first_pts=0", "-c:a", "aac_at", "-b:a", "192k"]
ORIGINALE_BEHALTEN = True        # VOB/IFO-Dateien (verlustfreie Kopie der Disc) mit ablegen
VIDEO_EXT = r"\.(vob|vro|mts|m2ts|mod|tod|mpg|mpeg|mp4|m4v|mov|avi|mkv|3gp|wmv)$"
INDEX_EXT = r"\.(vob|vro|mts|m2ts|mod|tod|mpg|mpeg)$"
os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/opt/local/bin:" + os.environ.get("PATH", "")
LOG = os.path.join(ROOT, "protokoll.txt")
ZUORDNUNG = os.path.join(ROOT, "zuordnung_original_mp4.csv")   # welche MP4 aus welchem Original entstand
LESEFEHLER = os.path.join(ROOT, "lesefehler.json")   # Ordner von Discs, die mit unlesbaren Stellen gesichert wurden
ORIGINAL_ORDNER = "DVD"     # Unterordner für VOB/IFO im fertigen Ordner; bei Gruppen mehrerer Discs "Teil 1", "Teil 2" ...
lock = threading.RLock()
dialoglock = threading.RLock()  # RLock: fragen() hält ihn um frage_name() herum, dialog() nimmt ihn erneut
status = {}                      # Schlüssel -> Text für die Statuszeile


# ---------------------------------------------------------------- Anzeige
def zeile():
    teile = [v for _, v in sorted(status.items())]
    t = "  |  ".join(teile) if teile else "Warte auf eine DVD oder einen USB-Stick (Eingabetaste: Auswahl) ..."
    breite = shutil.get_terminal_size((120, 20)).columns - 1
    return t[:breite]


def melde(msg, lw=None):
    z = time.strftime("%H:%M:%S") + "  " + ("Laufwerk %s: " % lw if lw else "") + msg
    with lock:
        sys.stdout.write("\r\x1b[2K" + z + "\n" + zeile())
        sys.stdout.flush()
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d ") + z + "\n")
    notiz("[Meldung] " + z)


FEHLERCODES = os.path.join(ROOT, "fehlercodes.txt")
INHALTE = os.path.join(ROOT, "disc_inhalte")     # je eingelegter Disc eine Textdatei: Technik, alle Dateien, Ergebnis
faden = threading.local()        # faden.inhalt: Inhaltsdatei der Disc, an der dieser Thread arbeitet


def notiz(text):
    """Hängt Text an die Inhaltsdatei der Disc dieses Threads an. Fehler dabei dürfen die Sicherung nie stören."""
    p = getattr(faden, "inhalt", None)
    if p:
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(text.rstrip("\n") + "\n")
        except (OSError, ValueError):
            pass


def mit_notiz(funktion):
    """Für Threads, die eine Disc nach dem Auswerfen fertigstellen: behält deren Inhaltsdatei bei."""
    p = getattr(faden, "inhalt", None)

    def lauf(*a):
        faden.inhalt = p
        funktion(*a)
    return lauf


def code(grund, lw=None):
    """Vergibt einen fortlaufenden Fehlercode (F001, F002 ...) und schreibt dazu alles, was später zur
    Klärung nötig ist, in fehlercodes.txt: Grund, Fehlermeldung mit Ablauf (bei Ausnahmen), Laufwerksstatus und Spuren.
    Gibt den Satz zurück, der an die Meldung angehängt wird; der Code gehört auf die Disc."""
    import traceback
    info = ""
    if lw:
        info = sh_laufwerk(["drutil", "-drive", lw, "status"]).stdout + sh_laufwerk(["drutil", "-drive", lw, "trackinfo"]).stdout
    tb = traceback.format_exc()
    with lock:
        try:
            with open(FEHLERCODES, encoding="utf-8") as f:
                n = sum(1 for z in f if z.startswith("=== F"))
        except OSError:
            n = 0
        c = "F%03d" % (n + 1)
        with open(FEHLERCODES, "a", encoding="utf-8") as f:
            f.write("=== %s  %s  Laufwerk %s\nGrund: %s\n%s%s\n" % (
                c, time.strftime("%Y-%m-%d %H:%M:%S"), lw or "-", grund,
                tb if not tb.startswith("NoneType: None") else "", info))
            if getattr(faden, "inhalt", None):
                f.write("Alle Dateien und Technik der Disc: %s\n\n" % os.path.relpath(faden.inhalt, ROOT))
    notiz("\n### CODE %s, %s\n%s" % (c, time.strftime("%H:%M:%S"), grund))
    return " CODE %s (bitte auf die Disc schreiben)." % c


def anzeige_schleife():
    while True:
        try:
            with lock:
                sys.stdout.write("\r\x1b[2K" + zeile())
                sys.stdout.flush()
        except Exception:
            pass                    # die Anzeige darf nie das Programm stören
        time.sleep(0.5)


def mmss(s):
    s = max(0, int(s))
    return "%d:%02d" % (s // 60, s % 60)


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


class LaufwerkHaengt(Exception):
    """Das Laufwerk beantwortet Anfragen nicht, weil es noch an einer unlesbaren Stelle arbeitet."""


haenger = {}                     # Befehl -> Prozess, der noch auf das Laufwerk wartet


def sh_laufwerk(cmd, zeit=60):
    """Wie sh(), aber mit Zeitgrenze, für Befehle an das Laufwerk (drutil, diskutil). Steckt das Laufwerk an einem
    Kratzer fest, antwortet es auf nichts, und der Befehl lässt sich nicht einmal beenden (am 2026-12-21 hing
    "drutil list" 38 min). Dann kommt sofort returncode 124 zurück, und derselbe Befehl wird erst wieder
    gestartet, wenn der hängende zu Ende ist."""
    k = " ".join(cmd)
    with lock:
        alt = haenger.get(k)
        if alt is not None and alt.poll() is None:
            return subprocess.CompletedProcess(cmd, 124, "", "")
        haenger.pop(k, None)
    beginn = time.time()
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = p.communicate(timeout=zeit)
        return subprocess.CompletedProcess(cmd, p.returncode, out, err)
    except subprocess.TimeoutExpired:
        p.kill()
        with lock:
            haenger[k] = p
            # Auch ein hängender Befehl zählt beim Wächter, sonst käme der Hinweis erst viel später
            zugriffe.setdefault("befehl", [beginn, cmd[2] if cmd[1:2] == ["-drive"] else "1", False])
        return subprocess.CompletedProcess(cmd, 124, "", "")


zugriffe = {}                    # laufende Lesezugriffe: Kennung -> [Beginn, Laufwerk, schon gemeldet]
HAENGT_NACH = 5 * 60             # Sekunden, die ein einziger Lesezugriff dauern darf, bevor ein Hinweis kommt


class Zugriff:
    """Meldet einen Lesezugriff auf die Disc beim Wächter an, solange er läuft."""

    def __init__(self, lw):
        self.lw = lw

    def __enter__(self):
        zugriffe[id(self)] = [time.time(), self.lw, False]

    def __exit__(self, *_):
        zugriffe.pop(id(self), None)


NEU_ANMELDEN_NACH = 30           # Sekunden Hängen, nach denen das Laufwerk per Software neu angemeldet wird
DVDRESET_C = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dvdreset.c")
DVDRESET = os.path.expanduser("~/Library/Application Support/DVD-Digitalisierung/dvdreset")
reset_erlaubt = set()            # Laufwerke, deren Disc gerade erkannt oder verglichen wird; noch geht nichts verloren
neu_angemeldet = {}              # Laufwerk -> laufendes dvdreset (None, solange es arbeitet; False, wenn es nicht ging)


def laufwerk_neu_anmelden(lw):
    """Befreit ein hängendes Laufwerk, als würde man das USB-Kabel ab- und wieder anstecken (mit einer
    zerkratzten DVD erprobt). Danach liest disc_bearbeiten die Disc direkt. True, wenn das Hängen damit beendet ist."""
    with lock:
        if lw not in reset_erlaubt or lw in neu_angemeldet:
            return False
        neu_angemeldet[lw] = None
    status["1lw%s" % lw] = "Laufwerk %s: hängt, wird neu gestartet ..." % lw
    p, antwort = None, ""
    try:
        if not os.path.exists(DVDRESET) or os.path.getmtime(DVDRESET) < os.path.getmtime(DVDRESET_C):
            os.makedirs(os.path.dirname(DVDRESET), exist_ok=True)
            r = sh(["clang", "-O2", "-o", DVDRESET, DVDRESET_C, "-framework", "CoreFoundation", "-framework", "IOKit",
                    "-framework", "DiskArbitration"])
            if r.returncode:
                raise OSError("dvdreset ließ sich nicht übersetzen: " + r.stderr[-300:])
        p = subprocess.Popen([DVDRESET], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        if select.select([p.stdout], [], [], 30)[0]:
            antwort = p.stdout.readline().strip()
    except OSError as e:
        antwort = str(e)
    if antwort == "ok":
        neu_angemeldet[lw] = p
        melde("Das Laufwerk hing an einer unlesbaren Stelle und wurde automatisch neu gestartet. Die Disc wird jetzt "
              "direkt gelesen.", lw)
        return True
    if p:
        p.kill()
    neu_angemeldet[lw] = False
    melde("Das hängende Laufwerk ließ sich nicht automatisch neu starten (%s)." % (antwort or "keine Antwort"), lw)
    return False


def pruefe_neu_angemeldet(lw):
    if neu_angemeldet.get(lw, False) is not False:
        raise LaufwerkHaengt("Laufwerk %s wurde neu angemeldet" % lw)


def laufwerk_waechter():
    """Zeigt an, wenn das Laufwerk an einer Stelle festhängt. Einen Zugriff, der im Laufwerk steckt, kann kein Programm
    abbrechen; dann hilft nur das Abziehen des USB-Kabels, und dafür kommt ein Hinweis."""
    while True:
        try:
            aktiv = set()
            with lock:
                if all(p.poll() is not None for p in haenger.values()):
                    zugriffe.pop("befehl", None)
            for z in list(zugriffe.values()):
                alter = time.time() - z[0]
                if alter < 20:
                    continue
                if alter > NEU_ANMELDEN_NACH and laufwerk_neu_anmelden(z[1]):
                    continue
                k = "1lw%sh" % (z[1] or "")
                aktiv.add(k)
                status[k] = "hängt seit %s min an einer unlesbaren Stelle" % mmss(alter)
                if alter > HAENGT_NACH and not z[2]:
                    schon = any(x[2] and x[1] == z[1] for x in list(zugriffe.values()))
                    z[2] = True
                    if schon:                # dasselbe Hängen wurde schon gemeldet
                        continue
                    c = code("Laufwerk %s hängt seit %d s in einem einzigen Lesezugriff" % (z[1], alter))
                    melde("Das Laufwerk hängt seit %d min an einer unlesbaren Stelle, und das lässt sich nicht per "
                          "Programm abbrechen. Bitte das USB-Kabel des Laufwerks abziehen, wieder anstecken und gleich "
                          "die Auswurftaste drücken. Das Programm läuft weiter, das Fenster offen lassen.%s"
                          % (alter // 60, c), z[1])
                    hinweis("Laufwerk hängt. Bitte USB-Kabel ab- und wieder anstecken und die Disc herausnehmen." + c)
            for k in [k for k in list(status) if re.match(r"1lw.*h$", k) and k not in aktiv]:
                status.pop(k, None)
        except Exception:
            pass
        time.sleep(1)


def q(s):
    return s.replace("\\", "/").replace('"', "'")


def dialog(script):
    with dialoglock:
        r = sh(["osascript", "-e", script])
        return r.stdout.strip() if r.returncode == 0 else None


# Hinweise, bei denen man etwas tun muss, können zusätzlich als Erinnerung aufs iPhone kommen: Eine sofort fällige
# Erinnerung in einer eigenen Liste der App Erinnerungen meldet sich über iCloud auf allen Geräten.
ERINNERUNG_LISTE = ""     # z. B. "DVD-Programm" schaltet die Hinweise fürs iPhone ein; die Liste wird dafür angelegt
ERINNERUNG_SKRIPT = '''on run argv
set listenname to item 1 of argv
with timeout of 100 seconds
tell application "Reminders"
if not (exists list listenname) then make new list with properties {name:listenname}
set l to list listenname
delete (every reminder of l whose creation date < ((current date) - 12 * hours))
set d to (current date) + 5
make new reminder at end of reminders of l with properties {name:(item 2 of argv), due date:d, remind me date:d}
end tell
end timeout
end run
'''
erinnerung_fehler = []


def erinnerung(text):
    """Legt die Erinnerung im Hintergrund an, damit nichts darauf wartet. Einträge in der eigenen Liste, die älter als
    12 Stunden sind, werden gelöscht. Beim ersten Mal fragt macOS, ob das Terminal die App Erinnerungen steuern darf."""
    if not ERINNERUNG_LISTE:
        return

    def senden():
        try:
            r = subprocess.run(["osascript", "-", ERINNERUNG_LISTE, "DVD: " + text], input=ERINNERUNG_SKRIPT,
                               capture_output=True, text=True, timeout=120)
            fehler = r.stderr.strip() if r.returncode else ""
        except Exception as e:
            fehler = str(e)
        if fehler and not erinnerung_fehler:     # nur einmal melden, nicht bei jedem Hinweis
            erinnerung_fehler.append(fehler)
            melde("Der Hinweis fürs iPhone ließ sich nicht anlegen (%s). Tipp: in den Systemeinstellungen unter Datenschutz "
                  "und Sicherheit, Automation, dem Terminal die App Erinnerungen erlauben." % fehler[-150:])
    threading.Thread(target=senden, daemon=True).start()


def hinweis(text):
    subprocess.Popen(["osascript", "-e", 'display notification "%s" with title "DVD-Digitalisierung" '
                      'sound name "Glass"' % q(text)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    erinnerung(text)


def zuordnung(zeilen):
    """Schreibt Zeilen (Ergebnis, Original, MP4, Hinweis) in die gemeinsame Zuordnungsliste."""
    try:
        # Größen und Längen vor dem Sperren ermitteln: ffprobe kann dauern, und solange die Sperre
        # gehalten wird, wartet die Statuszeile
        fertig = []
        for erg, orig, mp4, hinw in zeilen:
            ob = os.path.getsize(orig) if orig and os.path.isfile(orig) else ""
            mb = os.path.getsize(mp4) if mp4 and os.path.isfile(mp4) else ""
            md = round(dauer(mp4), 1) if mb and mp4.lower().endswith(".mp4") else ""
            fertig.append([time.strftime("%Y-%m-%d %H:%M"), erg, orig, ob, mp4 or "", mb, md, "DVD digitalisiert", hinw])
        with lock, open(ZUORDNUNG, "a", newline="", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0, os.SEEK_END)           # Größe erst nach dem Sperren messen
            neu = f.tell() == 0
            if neu:
                f.write(chr(0xFEFF))         # BOM, damit Excel die Umlaute erkennt
            w = csv.writer(f, delimiter=";")
            if neu:
                w.writerow(["Zeit", "Ergebnis", "Original", "Original_Bytes", "MP4", "MP4_Bytes", "MP4_Dauer_s", "Art", "Hinweis"])
            w.writerows(fertig)
    except Exception as e:
        melde("Zuordnungsliste konnte nicht geschrieben werden: %s" % e)


# ---------------------------------------------------------------- Laufwerk
def laufwerke():
    out = sh_laufwerk(["drutil", "list"]).stdout
    return [l.split()[0] for l in out.splitlines() if re.match(r"\s*\d+\s", l)]


def disc_status(lw):
    r = sh_laufwerk(["drutil", "-drive", lw, "status"])
    if r.returncode == 124:
        raise LaufwerkHaengt("Laufwerk %s antwortet nicht" % lw)
    out = r.stdout
    dev = re.search(r"Name:\s*(/dev/disk\d+)", out)
    typ = re.search(r"Type:\s*(\S+)", out)
    if "No Media" in out or not dev:
        return None, None
    return (typ.group(1) if typ else "?"), dev.group(1)


def mountpoints(dev):
    """Alle Orte, an denen die Disc eingehängt ist. Eine DVD hängt als Ganzes unter /Volumes, eine Daten-CD dagegen
    als Teilbereich (disk4s1), eine CD mit mehreren Brennvorgängen auch mehrfach. Bis 2026-12-21 wurde nur die
    Disc als Ganzes geprüft; Daten-CDs galten deshalb als nicht eingehängt und wurden als leer gemeldet."""
    def suchen():
        erg = []

        def sammle(e):
            if e.get("MountPoint") and e["MountPoint"] not in erg:
                erg.append(e["MountPoint"])
            for x in e.get("Partitions", []) + e.get("APFSVolumes", []):
                sammle(x)
        r = sh_laufwerk(["diskutil", "list", "-plist", dev])
        if r.returncode == 0:
            for e in plistlib.loads(r.stdout.encode()).get("AllDisksAndPartitions", []):
                sammle(e)
        r = sh_laufwerk(["diskutil", "info", "-plist", dev])
        if r.returncode == 0:
            sammle(plistlib.loads(r.stdout.encode()))
        # Bei CDs lässt diskutil die Teilbereiche in dieser Liste leer, mount nennt sie
        for z in sh_laufwerk(["/sbin/mount"]).stdout.splitlines():
            m = re.match(re.escape(dev) + r"(?:s\d+)* on (/.*) \([^()]*\)$", z)
            if m and m.group(1) not in erg:
                erg.append(m.group(1))
        return erg
    for i in range(45):
        erg = suchen()
        if erg:
            time.sleep(2)            # weitere Teilbereiche hängen kurz danach
            return suchen() or erg
        if i in (15, 30):
            sh_laufwerk(["diskutil", "mountDisk", dev])
        time.sleep(1)
    return []


def disc_proben(dev, lw):
    """Für Discs, die sich nicht einhängen lassen: sucht am Anfang der Disc und ihrer Teilbereiche nach Kennungen
    bekannter Dateisysteme und nach lesbarem Text, und legt die gelesenen Sektoren als .bin neben die Inhaltsdatei."""
    kennungen = {b"CD001": "ISO 9660", b"BEA01": "UDF (Anfang)", b"NSR02": "UDF 1.x", b"NSR03": "UDF 2.x",
                 b"DVDVIDEO-VTS": "DVD-Video-Titel", b"DVDVIDEO-VMG": "DVD-Video-Menü", b"CD-I ": "CD-i",
                 b"ftyp": "MP4/MOV", b"\xff\xd8\xff\xe1": "JPEG mit EXIF", b"MPEGVIDEO": "Video-CD", b"VIDEO_CD": "Video-CD",
                 b"\x00\x00\x01\xba": "MPEG-Programmstrom", b"ID3": "MP3", b"RIFF": "AVI oder WAV", b"%PDF": "PDF"}
    for d in [dev] + sorted(glob.glob(dev + "s[0-9]*")):
        try:
            f = os.open("/dev/r" + os.path.basename(d), os.O_RDONLY)
        except OSError as e:
            notiz("%s: nicht zu öffnen (%s)" % (d, e))
            continue
        try:
            daten, art, t0 = b"", "", time.time()
            for groesse in (2048, 2352):         # eine CD als Ganzes hat Sektoren zu 2352 Bytes, sonst 2048
                for start in (0, 64, 128, 192, 256, 320, 512, 1024, 2048, 8192):
                    if time.time() - t0 > 60:
                        break
                    try:
                        with Zugriff(lw):
                            os.lseek(f, start * groesse, 0)
                            daten += os.read(f, 32 * groesse)
                        art = "%d Bytes je Sektor" % groesse
                    except OSError as e:
                        notiz("%s: Sektor %d (%d Bytes) nicht lesbar: %s" % (d, start, groesse, e))
                        if start == 0:
                            break
                if daten:
                    break
            if not daten:
                continue
            gefunden = ["%s (%dx)" % (n, daten.count(k)) for k, n in kennungen.items() if k in daten]
            notiz("%s: %d kB gelesen, %s. Gefundene Kennungen: %s" % (d, len(daten) // 1024, art, ", ".join(gefunden) or "keine"))
            i = daten.find(b"\x01CD001")
            if i >= 0:
                notiz("   Name laut ISO 9660: %s" % daten[i + 40:i + 72].decode("latin1").strip())
            # Dateinamen, auch in der Joliet-Schreibweise (zwei Bytes je Zeichen); übriger Text wäre meist Bildrauschen
            muster = r"[\w][\w .()~+-]{0,60}\.[A-Za-z0-9]{2,4}\b"
            texte = [daten.decode("latin1"), daten.decode("utf-16-be", "replace"), daten[1:].decode("utf-16-be", "replace")]
            namen = [n for t in texte for n in re.findall(muster, t, re.A) if len(n) > 6]
            notiz("   Mögliche Dateinamen: " + (" | ".join(dict.fromkeys(namen))[:6000] or "keine"))
            if getattr(faden, "inhalt", None):
                with open("%s %s.bin" % (faden.inhalt[:-4], os.path.basename(d)), "wb") as o:
                    o.write(daten)
        finally:
            os.close(f)


def inhalt_schreiben(lw, dev, typ, mps):
    """Legt für die Disc eine Textdatei in disc_inhalte an: Technik (drutil, diskutil) und jede Datei mit Größe und
    Datum, auch Dokumente, Musik und versteckte. So lässt sich später klären, was auf einer Disc war, ohne sie noch
    einmal einzulegen. Gibt {Endung: Anzahl} der Dateien zurück, die weder Foto noch Video sind."""
    faden.inhalt = None
    try:
        os.makedirs(INHALTE, exist_ok=True)
        name = "ohne Dateisystem" if not mps else re.sub(r'[/:\\\x00-\x1f*?"<>|]', "-", os.path.basename(mps[0]))
        faden.inhalt = os.path.join(INHALTE, "%s %s.txt" % (time.strftime("%Y-%m-%d %H-%M-%S"), name[:60]))
        notiz("Disc vom %s, Laufwerk %s, Typ %s, %s\nEingehängt unter: %s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), lw, typ, dev, ", ".join(mps) or "gar nicht"))
        haengt = False
        for cmd in (["drutil", "-drive", lw, "status"], ["drutil", "-drive", lw, "trackinfo"], ["diskutil", "list", dev]):
            # Am 2026-12-21 kosteten vier Anfragen an ein hängendes Laufwerk je 60 s, nur für diese Auskunft
            r = sh_laufwerk(cmd, 20 if mps else 60)
            notiz("### %s\n%s" % (" ".join(cmd), r.stdout))
            if r.returncode == 124:
                haengt = True
                notiz("Das Laufwerk antwortet nicht, weitere technische Angaben entfallen.")
                break
        if not mps:
            disc_proben(dev, lw)
        andere = {}
        for mp in mps:
            zeilen, arten, summe = [], {}, 0
            r = "" if haengt else sh_laufwerk(["diskutil", "info", mp], 20).stdout
            notiz("### diskutil info %s\n%s" % (mp, r))
            for w, ds, fs in os.walk(mp, onerror=lambda e: zeilen.append("ORDNER NICHT LESBAR  %s" % e)):
                ds.sort()
                for d in sorted(fs):
                    p = os.path.join(w, d)
                    rel = os.path.relpath(p, mp)
                    e = os.path.splitext(d)[1].lower() or "(ohne)"
                    try:
                        with Zugriff(lw):
                            st = os.lstat(p)
                        g, datum = st.st_size, time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
                    except (OSError, ValueError, OverflowError) as x:
                        g, datum = 0, "nicht lesbar (%s)" % x
                    arten.setdefault(e, [0, 0])
                    arten[e][0] += 1
                    arten[e][1] += g
                    summe += g
                    zeilen.append("%14d  %s  %s" % (g, datum, rel))
                    if not medienart(rel) and not d.startswith(".") and not re.search(r"\.(ifo|bup|vob|vro|ini|db|inf)$", d, re.I) \
                            and not re.search(r"(^|/)\.", rel):
                        andere[e] = andere.get(e, 0) + 1
            notiz("### Dateien unter %s: %d, zusammen %.1f MB\nNach Endung: %s\n         Bytes  Datum             Pfad\n%s\n" % (
                mp, sum(a for a, _ in arten.values()), summe / 1e6,
                ", ".join("%s %d (%.1f MB)" % (e, a, g / 1e6) for e, (a, g) in sorted(arten.items(), key=lambda x: -x[1][1])),
                "\n".join(zeilen)))
        notiz("### Ablauf")
        return andere
    except Exception as e:             # die Liste ist nur zur Auskunft und darf die Sicherung nie verhindern
        notiz("Inhaltsliste unvollständig: %r" % e)
        return {}


def disc_weg(dev, mp=None):
    """Wurde die Disc mitten in der Arbeit entfernt oder das Laufwerk abgezogen?"""
    if dev in leser_aktiv:            # beim direkten Lesen ist die Disc ausgehängt, und /dev/diskN gibt es nicht
        return leser_aktiv[dev].proc.poll() is not None
    return not os.path.exists(dev) or bool(mp and mp.startswith("/Volumes/") and not os.path.isdir(mp))


def auswerfen(lw, dev):
    for _ in range(5):
        if dev:
            sh_laufwerk(["diskutil", "unmountDisk", "force", dev])
        sh_laufwerk(["drutil", "-drive", lw, "eject"])
        time.sleep(1)
        try:
            if disc_status(lw)[1] is None:
                return
        except LaufwerkHaengt:
            pass
        time.sleep(2)
    melde("Die Disc ließ sich nicht auswerfen. Bitte die Auswurftaste am Laufwerk drücken.", lw)


def disc_inhalt(mp):
    """(Art, alle zu sichernden Dateien, Videodateien), Pfade relativ zur Disc."""
    for ordner, muster in (("VIDEO_TS", r"VTS_\d\d_[1-9]\.VOB$"), ("DVD_RTAV", r"\.VRO$")):
        p = os.path.join(mp, ordner)
        if os.path.isdir(p):
            alle = sorted(os.path.join(ordner, f) for f in os.listdir(p) if os.path.isfile(os.path.join(p, f)))
            videos = [f for f in alle if re.search(muster, f, re.I)]
            if videos:
                return ("DVD-Video" if ordner == "VIDEO_TS" else "DVD-VR"), alle, videos
    medien = medien_liste(mp)
    return ("Daten-Disc", medien, medien) if medien else (None, [], [])


def kopf_hash(pfad, n=2 * 1024 * 1024):
    with open(pfad, "rb") as f:
        return hashlib.sha1(f.read(n)).hexdigest()


def disc_oeffnen(p):
    """Öffnet eine Datei auf der Disc ohne Vorauslesen und Zwischenspeicher. So holt jeder read() genau das verlangte
    Stück vom Laufwerk, und eine unlesbare Stelle dahinter hält ihn nicht auf."""
    f = open(p, "rb", buffering=0)
    for befehl, wert in ((48, 1), (45, 0)):       # F_NOCACHE an, F_RDAHEAD aus
        try:
            fcntl.fcntl(f.fileno(), befehl, wert)
        except OSError:
            pass
    return f


class ZuLangsam(OSError):
    pass


VERGLEICH_ZEIT = 20              # Sekunden je Datei beim Vergleich mit einer früheren Fassung; normal sind unter 1 s


def kopf_hash_disc(p, lw, n=2 * 1024 * 1024):
    """Wie kopf_hash, aber für Dateien auf der Disc: bricht mit ZuLangsam ab, wenn das Lesen zu lange dauert."""
    h, rest, t = hashlib.sha1(), min(n, os.path.getsize(p)), time.time()
    with disc_oeffnen(p) as f:
        while rest > 0:
            with Zugriff(lw):
                b = f.read(min(rest, LESEBLOCK))
            if not b:
                raise OSError("Datei endet zu früh")
            h.update(b)
            rest -= len(b)
            if rest > 0 and time.time() - t > VERGLEICH_ZEIT:
                raise ZuLangsam("Lesen dauert zu lange")
    return h.hexdigest()


# ---------------------------------------------------------------- Ablage im Ordner Output
luecken_index, index_bereit = {}, threading.Event()


def ins_register(pfad):
    """Kommt eine Datei im Ordner Output in den Index? Alle DVD- und Camcorder-Formate; andere Videos (MP4, AVI ...)
    nur in einem Ordner mit Originalen ("DVD", "Teil n", "Seite B"), also von Daten-DVDs, nicht die erzeugten MP4."""
    if re.search(r"_0\.vob$", pfad, re.I):
        return False
    if re.search(INDEX_EXT, pfad, re.I):
        return True
    teile = os.path.relpath(os.path.dirname(pfad), ZIEL_DIR).split(os.sep)
    return bool(re.search(VIDEO_EXT, pfad, re.I)) and any(
        t in (ORIGINAL_ORDNER, "Seite B") or re.match(r"Teil \d+$", t) for t in teile)


def original_wurzel(o):
    """Ordner mit den Originalen einer Disc zu einem Ordner, in dem eine ihrer Dateien liegt. Bei Daten-DVDs mit
    Unterordnern liegen die Dateien tiefer; gezählt wird der nächste Ordner "DVD", "Seite B" oder "Teil n" darüber."""
    p = o
    while p.startswith(ZIEL_DIR + os.sep):
        b = os.path.basename(p)
        if b in (ORIGINAL_ORDNER, "Seite B") or re.match(r"Teil \d+$", b):
            return p
        p = os.path.dirname(p)
    return o


def index_bauen():
    try:
        _index_bauen()
    finally:
        index_bereit.set()          # auch nach einem Fehler, sonst warten alle Laufwerke für immer


def _index_bauen():
    """Merkt sich die Discs, die nur mit Lücken gesichert wurden, damit sie beim nächsten Einlegen erkannt werden."""
    neu = {}
    for basis in lesefehler_laden():
        for wurzel, _, dateien in os.walk(basis):
            for p in (os.path.join(wurzel, d) for d in dateien):
                if ins_register(p):
                    try:
                        neu.setdefault((os.path.getsize(p), kopf_hash(p)), set()).add(wurzel)
                    except OSError:
                        pass
    with lock:
        luecken_index.clear()
        luecken_index.update(neu)


def lesefehler_laden():
    """{Ordner: unlesbare Bytes} der Discs, die mit Lesefehlern gesichert wurden."""
    try:
        with open(LESEFEHLER, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def lesefehler_setzen(frueher_ordner, schlecht):
    with lock:
        d = lesefehler_laden()
        if schlecht:
            d[frueher_ordner] = schlecht
        else:
            d.pop(frueher_ordner, None)
        with open(LESEFEHLER + ".tmp", "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(LESEFEHLER + ".tmp", LESEFEHLER)


def fassung_mit_luecken(mp, videos, lw=None):
    """(Ordner, Ordner mit den Originalen) einer früheren Fassung dieser Disc, die Lücken hat, sonst (None, None)."""
    index_bereit.wait()
    schaden, zaehler = lesefehler_laden(), {}
    if not schaden or not luecken_index:
        return None, None
    for rel in videos:
        p = os.path.join(mp, rel)
        try:
            schluessel = (os.path.getsize(p), kopf_hash_disc(p, lw))
            with lock:      # ablegen ergänzt den Index gleichzeitig
                treffer = list(luecken_index.get(schluessel, ()))
            for o in {original_wurzel(o) for o in treffer}:
                if os.path.isdir(o) and (o if os.path.basename(o) == "Seite B" else mp4_ordner(o)) in schaden:
                    zaehler[o] = zaehler.get(o, 0) + 1
        except OSError:
            pass
    if not zaehler:
        return None, None
    o = max(zaehler, key=zaehler.get)
    return mp4_ordner(o), o


def ziel_ordner(name, datum, endung=" (Video)"):
    jahre = re.findall(r"(?<!\d)(19[5-9]\d|20[0-4]\d)(?!\d)", name)     # auch "2009_Urlaub"
    # Ein Jahr am Anfang des Namens gilt; sonst das früheste ("2009 Geburtstag Oma (geb. 1950)" gehört nach 2009)
    vorn = re.match(r"(19[5-9]\d|20[0-4]\d)(?!\d)", name)
    jahr = vorn.group(1) if vorn else min(jahre) if jahre else (datum[:4] if datum else "Ohne Jahr")
    titel = name if (name.startswith(jahr) or jahr == "Ohne Jahr") else "%s %s" % (jahr, name)
    basis = os.path.join(ZIEL_DIR, jahr, titel + endung)
    ziel, n = basis, 2
    while os.path.exists(ziel):
        ziel, n = "%s %d" % (basis, n), n + 1
    return ziel


def kopiere(src, dst, fortschritt):
    with open(src, "rb") as a, open(dst, "wb") as b:
        while True:
            c = a.read(8 << 20)
            if not c:
                break
            b.write(c)
            fortschritt(len(c))


def ablage_rel(rel):
    """Pfad eines Originals im fertigen Ordner, ausgehend vom Pfad auf der Disc. Die MP4 liegen oben im Ordner, die
    Originale im Unterordner "DVD". VIDEO_TS und DVD_RTAV liegen dort
    flach, Dateien von Daten-DVDs behalten ihre Unterordner."""
    teile = rel.split(os.sep)
    if len(teile) == 2 and teile[0].upper() in ("VIDEO_TS", "DVD_RTAV"):
        return os.path.join(ORIGINAL_ORDNER, teile[1])
    return os.path.join(ORIGINAL_ORDNER, rel)


def mp4_ordner(o):
    """Ordner mit den MP4 zu einem Ordner mit Originalen ("DVD", "Teil 2", "Seite B" liegen darunter)."""
    while o and (os.path.basename(o) in (ORIGINAL_ORDNER, "Seite B") or re.match(r"Teil \d+$", os.path.basename(o))):
        o = os.path.dirname(o)
    return o


def originale(ordner):
    """Alle Dateien der lokalen Disc-Kopie als (Pfad, Pfad im fertigen Ordner), in jeder Tiefe."""
    disc = os.path.join(ordner, "disc")
    return sorted((os.path.join(w, d), ablage_rel(os.path.relpath(os.path.join(w, d), disc)))
                  for w, _, ds in os.walk(disc) for d in ds)


def ziel_bereit(schluessel=None):
    os.makedirs(ZIEL_DIR, exist_ok=True)      # falls der Ordner Output inzwischen gelöscht wurde


AUFTRAG = "ablage.json"           # liegt im fertig umgewandelten Ordner, bis alles am Ziel ist


def ablegen(ordner, m, schluessel):
    """Legt einen fertig umgewandelten Ordner ans Ziel, trägt ihn in die Listen ein und löscht ihn auf dem Mac. Gibt den
    Zielordner zurück. m: name, datum, paare [(Original auf der Disc, MP4-Name oder "", Hinweis)], schlecht (unlesbare
    Bytes oder None). m steht auch in ablage.json; wird das Programm vorher beendet, macht der nächste Start dort weiter."""
    def merken():
        with open(os.path.join(ordner, AUFTRAG + ".tmp"), "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=1)
        os.replace(os.path.join(ordner, AUFTRAG + ".tmp"), os.path.join(ordner, AUFTRAG))
    mp4s = sorted(glob.glob(os.path.join(glob.escape(ordner), "*.mp4")))
    if not mp4s:      # Schutz: ohne MP4 nichts ablegen, denn danach wird der lokale Ordner gelöscht
        raise RuntimeError("keine MP4 im Arbeitsordner gefunden")
    merken()
    ziel_bereit(schluessel)
    dateien = [(p, os.path.basename(p)) for p in mp4s] + (originale(ordner) if ORIGINALE_BEHALTEN else [])
    gesamt, erledigt = sum(os.path.getsize(p) for p, _ in dateien), [0]
    if not (m.get("ziel") and os.path.isdir(m["ziel"])):
        with lock:    # zwei Laufwerke mit gleichem Namen dürfen nicht denselben Ordner bekommen
            m["ziel"] = ziel_ordner(m["name"], m["datum"])
            os.makedirs(m["ziel"])
        merken()
    ziel = m["ziel"]

    def fs(n):
        erledigt[0] += n
        status[schluessel] = "%s: Speichere im Ordner Output %d %%" % (m["name"][:30], 100 * erledigt[0] / max(gesamt, 1))
    for p, rel in dateien:
        z = os.path.join(ziel, rel)
        if os.path.exists(z) and os.path.getsize(z) == os.path.getsize(p):     # vom vorigen Versuch
            fs(os.path.getsize(p))
            continue
        os.makedirs(os.path.dirname(z), exist_ok=True)
        kopiere_sicher(p, z, fs)
    with lock:
        for p, rel in dateien:
            z = os.path.join(ziel, rel)
            if ins_register(z):
                luecken_index.setdefault((os.path.getsize(p), kopf_hash(p)), set()).add(os.path.dirname(z))
    if m.get("schlecht") is not None:
        lesefehler_setzen(ziel, m["schlecht"])     # merken, damit ein erneutes Einlegen neu liest
    zeilen = []
    for v, mp4, h in m["paare"]:
        o, z = os.path.join(ziel, ablage_rel(v)), os.path.join(ziel, mp4) if mp4 else ""
        zeilen.append(("OK" if mp4 else "Fehler", o if os.path.exists(o) else z, z, h))
    zuordnung(zeilen)
    shutil.rmtree(ordner, ignore_errors=True)
    return ziel


def liegengebliebenes(ordner):
    """Legt beim Start ab, was beim letzten Mal schon umgewandelt, aber noch nicht am Ziel war."""
    for o in ordner:
        name = os.path.basename(o)
        try:
            with open(os.path.join(o, AUFTRAG), encoding="utf-8") as f:
                m = json.load(f)
            melde("\"%s\" war noch nicht abgelegt, das wird jetzt nachgeholt." % name)
            ziel = ablegen(o, m, "3rest")
            melde("FERTIG: \"%s\" liegt jetzt in \"%s\"." % (name, ziel.replace(ZIEL_DIR + "/", "")) + m.get("warnung", ""))
        except Exception as e:
            melde("PROBLEM beim Nachholen von \"%s\": %s. Der nächste Start versucht es wieder." % (name, e) + code("Nachholen %s: %s" % (o, e)))
        finally:
            status.pop("3rest", None)


# ---------------------------------------------------------------- DVD-Struktur
def bcd(b):
    return (b >> 4) * 10 + (b & 15)


def ptime(b):
    return bcd(b[0]) * 3600 + bcd(b[1]) * 60 + bcd(b[2]) + bcd(b[3] & 0x3f) / (25.0 if (b[3] >> 6) == 1 else 30000 / 1001.0)


def ifo_lesen(ifo):
    """Zellen [(erster Sektor, Start in 90-kHz-Takten)], Kapitelgrenzen in s, Gesamtdauer in s."""
    with open(ifo, "rb") as f:
        d = f.read()
    pgcit = struct.unpack(">I", d[0xCC:0xD0])[0] * 2048
    if pgcit == 0 or pgcit + 16 > len(d):
        raise ValueError("IFO ohne Titel-Tabelle")
    off = pgcit + struct.unpack(">I", d[pgcit + 12:pgcit + 16])[0]
    nprog, ncell = d[off + 2], d[off + 3]
    cpt = off + struct.unpack(">H", d[off + 0xE8:off + 0xEA])[0]
    pmap = off + struct.unpack(">H", d[off + 0xE6:off + 0xE8])[0]
    zellen, starts, t = [], [], 0.0
    for c in range(ncell):
        e = d[cpt + c * 24:cpt + c * 24 + 24]
        zellen.append((struct.unpack(">I", e[8:12])[0], round(t * 90000)))
        starts.append(t)
        t += ptime(e[4:8])
    # Kapitel zeigen auf ihre erste Zelle (1 bis Zahl der Zellen); ungültige Einträge (z. B. 0) auslassen,
    # sonst würde starts[-1] still das letzte Kapitel liefern
    kapitel = [starts[d[pmap + p] - 1] for p in range(nprog) if 1 <= d[pmap + p] <= len(starts)]
    if t <= 0 or not zellen:
        raise ValueError("leere IFO")
    return zellen, kapitel, t


def kapitel_datei(kapitel, dauer, ziel):
    zeilen = [";FFMETADATA1"]
    for i, s in enumerate(kapitel):
        e = kapitel[i + 1] if i + 1 < len(kapitel) else dauer
        zeilen += ["[CHAPTER]", "TIMEBASE=1/1000", "START=%d" % round(s * 1000), "END=%d" % round(e * 1000),
                   "title=Szene %d" % (i + 1)]
    with open(ziel, "w", encoding="utf-8") as f:
        f.write("\n".join(zeilen) + "\n")


def _ts(b, i):
    return ((b[i] >> 1) & 7) << 30 | b[i + 1] << 22 | (b[i + 2] >> 1) << 15 | b[i + 3] << 7 | (b[i + 4] >> 1)


def _ts_setzen(b, i, v):
    # Negativ (Paket liegt mehr als BASIS vor dem Zellanfang): auf 0 setzen, sonst springt der Wert durch das
    # Abschneiden auf 33 Bit um 26,5 Stunden nach vorn
    v = max(0, v) & ((1 << 33) - 1)
    b[i] = (b[i] & 0xF1) | ((v >> 29) & 0x0E)
    b[i + 1] = (v >> 22) & 0xFF
    b[i + 2] = ((v >> 14) & 0xFE) | 1
    b[i + 3] = (v >> 7) & 0xFF
    b[i + 4] = ((v << 1) & 0xFE) | 1


BASIS = 90000                    # 1 s Vorlauf: Ton und Dekodierzeit liegen am Zellanfang etwas vor dem
                                 # Startzeitpunkt; ohne Vorlauf würden sie negativ (ffmpeg beginnt trotzdem bei 0)


class PSFix:
    """Macht die Zeitstempel einer Titelfolge durchgehend (siehe Kopf der Datei).
    Mit Zellen aus der IFO wird jede Zelle exakt dorthin gelegt, wo die IFO sie vorsieht.
    Ohne IFO wird an jedem Navigationspaket geprüft, ob die Zeitzählung springt; dann wird
    der neue Abschnitt nahtlos an das Ende des vorigen gehängt."""

    def __init__(self, zellen=None):
        self.zellen = sorted(zellen) if zellen else None
        self.k, self.sektor, self.offset, self.rest = -1, 0, None, b""
        self.ende = None          # Ende des letzten Abschnitts auf der neuen Zeitachse (90 kHz)
        self.dauer = 0.0          # Summe der Abschnittslängen in s (zur Prüfung ohne IFO)
        self.fehlt = 0.0          # Sekunden Film in unlesbaren Stellen; um bis zu so viel darf die MP4 kürzer sein
        self.bis, self.leer = 0, False     # Ende des letzten Abschnitts laut IFO-Zeitachse; seitdem Nullen gesehen?
        self.begonnen = False

    def _nav(self, s_ptm, e_ptm, in_zelle=b""):
        if self.zellen:
            if self.offset is None:
                self.offset = BASIS + self.zellen[max(self.k, 0)][1] - s_ptm
                if self.leer and len(in_zelle) == 4:
                    # Zellanfang unlesbar: Das Paket nennt selbst, wie weit es in der Zelle liegt (c_eltm)
                    weit = int(ptime(in_zelle) * 90000)
                    k = max(self.k, 0)
                    if k + 1 >= len(self.zellen) or self.zellen[k][1] + weit <= self.zellen[k + 1][1]:
                        self.offset += weit
            beginn = s_ptm + self.offset - BASIS
            if self.leer and beginn > self.bis:
                self.fehlt += (beginn - self.bis) / 90000.0
            self.bis, self.leer = max(self.bis, e_ptm + self.offset - BASIS), False
            return
        if self.offset is None:
            self.offset = BASIS - s_ptm
        elif self.ende is not None and abs(s_ptm + self.offset - self.ende) > 1800:     # Sprung um mehr als 20 ms
            self.offset = self.ende - s_ptm
        if 0 < e_ptm - s_ptm < 90000 * 5:     # ein Abschnitt dauert normal unter 1,2 s; über 5 s ist das Paket fehlerhaft
            self.ende = e_ptm + self.offset
            self.dauer = (self.ende - BASIS) / 90000.0
        else:
            self.ende = None      # Ende unbekannt: beim nächsten Paket nicht auf einen Sprung prüfen, Versatz behalten

    def _pack(self, b):
        while self.zellen and self.k + 1 < len(self.zellen) and self.sektor >= self.zellen[self.k + 1][0]:
            self.k, self.offset = self.k + 1, None
        if b[0:4] != b"\x00\x00\x01\xba":
            self.leer = self.leer or not any(b)
            return
        i = 14 + (b[13] & 7)
        while i + 9 <= 2048 and b[i:i + 3] == b"\x00\x00\x01":
            sid, ln = b[i + 3], struct.unpack(">H", b[i + 4:i + 6])[0]
            if sid == 0xBF and b[i + 6] == 0 and i + 27 <= 2048:
                self._nav(*struct.unpack(">II", b[i + 19:i + 27]), bytes(b[i + 31:i + 35]))
            elif (0xE0 <= sid <= 0xEF or 0xC0 <= sid <= 0xDF or sid == 0xBD) and (b[i + 6] & 0xC0) == 0x80 \
                    and self.offset is not None:     # alle Video- und Tonspuren, nicht nur die ersten
                fl = b[i + 7] >> 6
                if fl & 2 and i + 14 <= 2048:
                    _ts_setzen(b, i + 9, _ts(b, i + 9) + self.offset)
                if fl == 3 and i + 19 <= 2048:
                    _ts_setzen(b, i + 14, _ts(b, i + 14) + self.offset)
            i += 6 + ln
        if self.zellen and self.offset is None:
            # Navigationspaket am Zellanfang unlesbar: bis zum nächsten nichts mit falscher Zeit weitergeben
            b[:] = bytes(2048)

    def feed(self, data):
        data = self.rest + data
        n = len(data) // 2048 * 2048
        out, self.rest = bytearray(data[:n]), data[n:]
        mv = memoryview(out)
        for p in range(0, n, 2048):
            blk = bytearray(mv[p:p + 2048])
            self._pack(blk)
            mv[p:p + 2048] = blk
            self.sektor += 1
        if not self.begonnen:     # unlesbarer Anfang: die Nullen weglassen, sonst findet ffmpeg darin kein Video
            i = next((p for p in range(0, n, 2048) if any(out[p:p + 2048])), n)
            self.begonnen = i < n
            return bytes(out[i:])
        return bytes(out)


# ---------------------------------------------------------------- Umwandeln
def dauer(p):
    r = sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p])
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def kodierer():
    """HARDWARE, wenn dieser Mac das mit fester Qualität kann (Apple-Chips), sonst VIDEO."""
    if not hasattr(kodierer, "wahl"):
        r = sh(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=720x576:d=0.2"] + HARDWARE + ["-f", "null", "-"])
        kodierer.wahl = VIDEO if r.returncode else HARDWARE
    return kodierer.wahl


def ffmpeg_start(eingang, kapitel, ziel, pipe, filtr=FILTER, zeit=None, video=VIDEO):
    cmd = ["ffmpeg", "-hide_banner"] + ([] if pipe else ["-nostdin"]) + ["-v", "error", "-y",
           "-fflags", "+genpts+discardcorrupt", "-err_detect", "ignore_err"]
    cmd += (["-f", "mpeg", "-analyzeduration", "20M", "-probesize", "20M", "-i", "pipe:0"] if pipe else
            ["-analyzeduration", "100M", "-probesize", "100M", "-i", eingang])
    if kapitel:
        cmd += ["-i", kapitel, "-map_chapters", "1"]
    cmd += ["-map", "0:v:0", "-map", "0:a:0?"] + (["-vf", filtr] if filtr else []) + video + AUDIO
    if zeit:      # Aufnahmedatum (Datum der Datei auf der Disc), damit Fotos-Apps die MP4 richtig einsortieren
        cmd += ["-metadata", "creation_time=" + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(zeit))]
    cmd += ["-progress", "pipe:2", "-nostats", "-movflags", "+faststart", ziel]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE if pipe else subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def ffmpeg_ende(proc, schluessel=None, text=None, soll=0, anzeige=None, stillstand=None):
    """Wartet auf ffmpeg, zeigt den Fortschritt an und gibt die Fehlermeldungen zurück.
    anzeige: Dictionary der Statuszeile (video_umwandeln.py übergibt es), sonst status.
    stillstand: Sekunden ohne jede Ausgabe, nach denen ffmpeg beendet wird (z. B. weil ein Laufwerk nicht mehr liefert)."""
    fehler, zuletzt = [], [time.time()]

    def wache():
        while proc.poll() is None:
            if time.time() - zuletzt[0] > stillstand:
                proc.kill()
                return
            time.sleep(5)
    if stillstand:
        threading.Thread(target=wache, daemon=True).start()
    for z in iter(proc.stderr.readline, b""):
        zuletzt[0] = time.time()
        z = z.decode("utf-8", "replace").strip()
        if z.startswith("out_time_us=") and schluessel and soll:
            try:
                t = int(z.split("=")[1]) / 1e6
                (status if anzeige is None else anzeige)[schluessel] = "%s %d %%" % (text, min(99, 100 * t / soll))
            except ValueError:
                pass
        elif z and not re.match(r"[a-z0-9_]+=", z):    # Fortschrittszeilen ("out_time_us=...") sind keine Fehler
            fehler.append(z)
    proc.wait()
    return proc.returncode, "\n".join(fehler[-5:])


def pruefen(ziel, soll, fehlt=0):
    """fehlt: Sekunden in unlesbaren Stellen. Je nach Lage lässt ffmpeg sie weg oder behält die Lücke; beides ist richtig."""
    ist, spiel = dauer(ziel) if os.path.exists(ziel) else 0, max(2.0, soll * 0.01)
    return ist > 0 and (not soll or soll - fehlt - spiel < ist < soll + spiel), ist


class Titel:
    """Eine entstehende MP4: eine Titelfolge einer DVD-Video oder eine einzelne Videodatei."""

    def __init__(self, dateien, ifo, ziel, zeit=None):
        self.dateien, self.ifo, self.ziel, self.zeit = dateien, ifo, ziel, zeit
        self.zellen, self.kapitel, self.soll = None, None, 0
        self.video = VIDEO           # oder HARDWARE, siehe kodierer()
        self.zu_kurz = ""            # "nur 1:44 statt 56:22 min", siehe nachtraeglich_umwandeln()
        if ifo:
            try:
                self.zellen, kap, self.soll = ifo_lesen(ifo)
                self.kapitel = ziel[:-4] + ".kapitel.txt"
                kapitel_datei(kap, self.soll, self.kapitel)
            except Exception:
                self.zellen = None


def warnung(t):
    """Satz für die Meldung FERTIG, wenn ein Titel kürzer ist als im Inhaltsverzeichnis der DVD, sonst leer."""
    return (" ACHTUNG: %s ist wahrscheinlich unvollständig, %s. Bitte prüfen, ob alle VOB-Dateien ganz vorhanden sind."
            % (os.path.basename(t.ziel), t.zu_kurz)) if t.zu_kurz else ""


def titel_bilden(ordner, art, videos, name, zeit=None):
    disc = os.path.join(ordner, "disc")
    gruppen = []
    if art == "DVD-Video":
        nummern = sorted({os.path.basename(v)[4:6] for v in videos})
        for nr in nummern:
            dat = [os.path.join(disc, v) for v in videos if os.path.basename(v)[4:6] == nr]
            ifo = os.path.join(disc, "VIDEO_TS", "VTS_%s_0.IFO" % nr)
            if not os.path.exists(ifo):
                ifo = os.path.join(disc, "VIDEO_TS", "VTS_%s_0.BUP" % nr)
            gruppen.append((dat, ifo if os.path.exists(ifo) else None))
    else:
        gruppen = [([os.path.join(disc, v)], None) for v in videos]
    out = []
    for k, (dat, ifo) in enumerate(gruppen):
        ziel = os.path.join(ordner, name + (" - Teil %d" % (k + 1) if len(gruppen) > 1 else "") + ".mp4")
        out.append(Titel(dat, ifo, ziel, zeit))
        if art != "DVD-Video":
            out[-1].video = kodierer()
    return out


def nachtraeglich_umwandeln(t, schluessel, text):
    """Umwandlung aus den lokalen Dateien, wenn die Umwandlung beim Lesen nicht geklappt hat
    oder für Formate, die erst vollständig vorliegen müssen."""
    versuche = []
    if t.zellen:
        versuche.append("psfix")
    if t.dateien[0].upper().endswith(".VOB"):
        versuche.append("psfix ohne IFO")    # falls die IFO nicht zu den VOB-Dateien passt
    versuche.append("direkt")
    fehler, bezug = "", t.soll               # bezug: Länge, mit der das Ergebnis verglichen wird
    fehlt, t.zu_kurz = 0, ""
    for art in versuche:
        fx = None
        if art.startswith("psfix"):
            mit_ifo = art == "psfix"
            p = ffmpeg_start(None, t.kapitel if mit_ifo else None, t.ziel, pipe=True, zeit=t.zeit, video=t.video)
            fx = PSFix(t.zellen if mit_ifo else None)
            soll = t.soll if mit_ifo else 0

            def fuettern(p=p, fx=fx):
                try:
                    for f in t.dateien:
                        with open(f, "rb") as h:
                            for c in iter(lambda: h.read(4 << 20), b""):
                                p.stdin.write(fx.feed(c))
                except (OSError, ValueError):
                    pass
                finally:
                    try:
                        p.stdin.close()
                    except OSError:
                        pass
            threading.Thread(target=fuettern, daemon=True).start()
        else:
            soll = bezug
            quelle = t.dateien[0] if len(t.dateien) == 1 else "concat:" + "|".join(t.dateien)
            fo = sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=field_order",
                     "-of", "csv=p=0", t.dateien[0]]).stdout.strip()
            fo = (fo.splitlines() or [""])[0]           # bei MTS steht die Spur doppelt in der Ausgabe
            filtr = FILTER if fo in ("tt", "bb", "tb", "bt") or quelle.upper().endswith((".VOB", ".VRO")) else None
            p = ffmpeg_start(quelle, t.kapitel if t.zellen else None, t.ziel, pipe=False, filtr=filtr, zeit=t.zeit, video=t.video)
        rc, fehler = ffmpeg_ende(p, schluessel, text, soll or dauer(t.dateien[0]) * len(t.dateien))
        if fx is not None and not soll:
            soll = fx.dauer
            bezug = bezug or soll
        fehlt = fx.fehlt if fx is not None else fehlt      # unlesbare Stellen sind schon gemeldet
        ok, ist = pruefen(t.ziel, soll, fx.fehlt if fx is not None else 0)
        # Ohne IFO gilt auch eine abgeschnittene VOB als in Ordnung, deshalb hier mit der Länge laut IFO vergleichen
        t.zu_kurz = ("nur %s statt %s min" % (mmss(ist), mmss(t.soll))
                     if t.soll and ist < t.soll - fehlt - max(2.0, t.soll * 0.01) else "")
        if rc == 0 and ok:
            return True, ""
        # Letzter Versuch: eine kleine Abweichung wird mit Hinweis angenommen. Fehlt mehr als ein Zehntel, ist die
        # MP4 abgeschnitten; dann bleibt alles zur Prüfung im Arbeitsordner, statt als FERTIG abgelegt zu werden
        if art == "direkt" and rc == 0 and ist > 0 and (not soll or ist >= soll * 0.9):
            melde("Hinweis: %s ist %s lang, laut DVD-Inhaltsverzeichnis %s. Bitte kurz reinschauen."
                  % (os.path.basename(t.ziel), mmss(ist), mmss(soll)))
            return True, ""
        melde("Umwandlung (%s) von %s nicht in Ordnung, Länge %s statt %s. %s"
              % (art, os.path.basename(t.ziel), mmss(ist), mmss(soll), fehler))
    if t.video is HARDWARE:
        melde("Neuer Versuch ohne den Hardware-Kodierer ...")
        t.video = VIDEO
        return nachtraeglich_umwandeln(t, schluessel, text)
    return False, fehler


# ---------------------------------------------------------------- Lesen mit gleichzeitiger Umwandlung
CHUNK, SEKTOR = 2 * 1024 * 1024, 2048


class Strom:
    """Liest die lokal entstehende Kopie hinter dem Lesevorgang her und füttert ffmpeg damit.
    So bremst die Umwandlung das Laufwerk nie aus."""

    def __init__(self, titel, geschrieben):
        self.t, self.geschrieben, self.ok = titel, geschrieben, True
        self.proc = ffmpeg_start(None, titel.kapitel, titel.ziel, pipe=True, zeit=titel.zeit)
        self.fx = PSFix(titel.zellen)
        self.th = threading.Thread(target=self._lauf, daemon=True)
        self.err = threading.Thread(target=self._stderr, daemon=True)
        self.th.start()
        self.err.start()

    def _stderr(self):
        self.ergebnis = ffmpeg_ende(self.proc)

    def _lauf(self):
        try:
            for f in self.t.dateien:
                while f not in self.geschrieben:
                    time.sleep(0.2)
                pos = 0
                with open(f, "rb") as h:
                    while True:
                        stand, fertig = self.geschrieben[f]
                        if pos >= stand:
                            if fertig:
                                break
                            time.sleep(0.2)
                            continue
                        h.seek(pos)
                        c = h.read(min(stand - pos, 8 << 20))
                        pos += len(c)
                        self.proc.stdin.write(self.fx.feed(c))
        except Exception:
            self.ok = False
        finally:
            try:
                self.proc.stdin.close()
            except OSError:
                pass

    def fertig(self):
        self.th.join()
        self.err.join()
        rc, fehler = self.ergebnis
        if not self.t.soll:
            self.t.soll = self.fx.dauer
        ok, ist = pruefen(self.t.ziel, self.t.soll, self.fx.fehlt)
        if not (self.ok and rc == 0 and ok):
            melde("Umwandlung beim Lesen von %s nicht in Ordnung (Länge %s statt %s), wird wiederholt. %s"
                  % (os.path.basename(self.t.ziel), mmss(ist), mmss(self.t.soll), fehler))
            return False
        return True


class Lesestand:
    """Gemeinsamer Stand aller Lesevorgänge einer Disc: wie lange unlesbare Stellen das Laufwerk schon
    aufgehalten haben und wie viele Stellen übersprungen wurden."""

    def __init__(self, lw=None):
        self.fehlzeit, self.stellen, self.aufgegeben, self.lw = 0.0, 0, False, lw


# Unlesbare Stellen: Ein zerkratzter Sektor hält das Laufwerk oft 1 bis 2 Minuten auf, bevor der Mac einen Fehler
# meldet (gemessen am 2026-12-21). Deshalb wird nichts mehrfach versucht, was so lange gedauert hat, und hinter
# jeder unlesbaren Stelle wird ein Stück übersprungen (wie bei ddrescue). Folgen mehrere Fehler kurz hintereinander,
# wird der Sprung jeweils doppelt so groß.
# Eine schlechte Stelle liefert nicht immer einen Fehler: Am 2026-12-21 gab ein Laufwerk 128 kB erst nach 38 min
# richtig zurück. Deshalb gilt auch sehr langsames Lesen als schlechte Stelle, sobald es zweimal nacheinander vorkommt
# (einmal kann auch das Anlaufen der Disc sein).
LESEBLOCK = 64 * SEKTOR             # 128 kB je Zugriff; kleine Stücke, damit ein Zugriff nicht viele Kratzer trifft
SPRUNG_MIN = 1024 * 1024            # 1 MB (ca. 1 s Video) hinter der ersten unlesbaren Stelle überspringen
SPRUNG_MAX = 64 * 1024 * 1024       # höchstens 64 MB auf einmal
ZAEH = 2                            # Sekunden: dauert ein Block länger, ist die Stelle zerkratzt (normal: 0,05 s)
LANGSAM = 8                         # Sekunden: Grenze für die Suche nach IFO und im UDF-Dateisystem
BUDGET = 60                         # Sekunden Wartezeit an schlechten Stellen je Disc, danach immer der größte Sprung
ZURUECK_BIS = 150                   # Sekunden Wartezeit je Disc, bis zu denen das Ende einer Schadstelle genau gesucht wird
AUFGEBEN = 5 * 60                   # Sekunden Wartezeit je Disc, danach wird der Rest nicht mehr gelesen


def sicher_lesen(lies, groesse, schreib, stand):
    """Liest groesse Bytes über lies(pos, n) und gibt sie an schreib(bytes) weiter. Unlesbare Stellen werden
    mit Nullen gefüllt und übersprungen, sodass der Lauf auch bei Kratzern in absehbarer Zeit fertig wird.
    Gibt die Zahl der Bytes zurück, die als Nullen geschrieben wurden."""
    pos, sprung, sauber, zaeh, erneut, schlecht = 0, 0, 0, 0, False, 0
    luecke = 0                      # übersprungene Bytes direkt vor pos, noch nicht geschrieben

    def nullen(n):
        for k in range(0, n, CHUNK):
            schreib(bytes(min(CHUNK, n - k)))

    while pos < groesse:
        if stand.aufgegeben:
            nullen(luecke + groesse - pos)
            return schlecht + groesse - pos
        n = min(LESEBLOCK, groesse - pos)
        t = time.time()
        try:
            with Zugriff(stand.lw):
                b = lies(pos, n)
            ok = len(b) == n
        except OSError:
            ok = False
        dauer = time.time() - t
        if ok and luecke > 2 * SPRUNG_MIN and stand.fehlzeit < ZURUECK_BIS:
            # Der Sprung ging meist zu weit: das Ende der Schadstelle durch Halbieren suchen, damit weniger Video fehlt
            von, bis = pos - luecke, pos
            while bis - von > SPRUNG_MIN and stand.fehlzeit < ZURUECK_BIS:
                mitte, t = (von + bis) // 2 // LESEBLOCK * LESEBLOCK, time.time()
                try:
                    with Zugriff(stand.lw):
                        gut = len(lies(mitte, LESEBLOCK)) == LESEBLOCK
                except OSError:
                    gut = False
                if time.time() - t > ZAEH:
                    gut = False
                    stand.fehlzeit += time.time() - t
                von, bis = (von, mitte) if gut else (mitte, bis)
            if bis < pos:
                schlecht -= pos - bis
                luecke -= pos - bis
                pos = bis
                nullen(luecke)
                luecke = 0
                continue
        if ok:
            nullen(luecke)
            luecke = 0
            schreib(b)
            pos, erneut = pos + n, False
            if dauer <= ZAEH:
                sauber, zaeh = sauber + n, 0
                if sauber >= 8 * CHUNK:          # 16 MB ohne Fehler: der Kratzer ist vorbei
                    sprung = 0
                continue
            stand.fehlzeit += dauer
            sauber, zaeh = 0, zaeh + 1
            if zaeh >= 3:                        # dreimal nacheinander zäh: Daten sind da, aber dahinter überspringen
                n, zaeh = 0, 0
            elif stand.fehlzeit <= AUFGEBEN:     # ein- oder zweimal kann das Anlaufen der Disc sein
                continue
            else:
                n = 0
        else:
            stand.fehlzeit += dauer
            sauber, zaeh = 0, 0
            if not sprung and not erneut and dauer < 10:     # erster Fehler nach sauberem Lesen: einmal wiederholen
                erneut = True
                continue
        erneut = False
        sprung = SPRUNG_MAX if stand.fehlzeit > BUDGET or dauer > 30 else min(SPRUNG_MAX, max(SPRUNG_MIN, 2 * sprung))
        weg = min(groesse - pos, n + sprung)
        if weg:
            luecke += weg
            pos, schlecht = pos + weg, schlecht + weg
            stand.stellen += 1
        if stand.fehlzeit > AUFGEBEN:
            stand.aufgegeben = True
    nullen(luecke)
    return schlecht


# ---------------------------------------------------------------- Direktes Lesen am Mac vorbei
# Über das Dateisystem oder /dev/rdiskN dauert ein Fehler ca. 2 min (gemessen am 2026-12-21). Das Hilfsprogramm dvdlese
# spricht das Laufwerk selbst an und verlangt schnelles Aufgeben; ein Fehler dauert dann höchstens ca. 9 s. Die Disc wird
# dafür ausgehängt. Klappt das nicht, liest das Programm wie früher über das Dateisystem.
DVDLESE_C = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dvdlese.c")
# Aus geschützten Ordnern wie Downloads gestartet verweigert macOS den Zugriff auf das Laufwerk (0xe00002be, getestet am 2026-12-21)
DVDLESE = os.path.expanduser("~/Library/Application Support/DVD-Digitalisierung/dvdlese")
leser_aktiv = {}                 # /dev/diskN -> Direktleser
direkt = {}                      # Pfad auf der Disc -> (Direktleser, [(Dateianfang, Byte auf der Disc, Länge)], Größe, stat)


class Direktleser:
    def __init__(self, lw, dev):
        if len(laufwerke()) != 1:     # dvdlese nimmt das erste Laufwerk, bei mehreren wäre es womöglich das falsche
            raise OSError("mehrere Laufwerke angeschlossen")
        if not os.path.exists(DVDLESE) or os.path.getmtime(DVDLESE) < os.path.getmtime(DVDLESE_C):
            os.makedirs(os.path.dirname(DVDLESE), exist_ok=True)
            r = sh(["clang", "-O2", "-o", DVDLESE, DVDLESE_C, "-framework", "CoreFoundation", "-framework", "IOKit"])
            if r.returncode:
                raise OSError("dvdlese ließ sich nicht übersetzen: " + r.stderr[-300:])
        self.lw, self.dev = lw, dev
        sh_laufwerk(["diskutil", "unmountDisk", "force", dev])
        self.proc = subprocess.Popen([DVDLESE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        leser_aktiv[dev] = self
        if len(self.proc.stdout.read(4)) != 4:
            self.zu()
            raise OSError("Laufwerk nicht direkt ansprechbar")

    def lies(self, byte, n):
        """n Bytes ab Byte byte der Disc (durch 2048 teilbar); OSError, wenn die Stelle unlesbar ist."""
        if byte % SEKTOR:
            raise OSError("Stelle liegt nicht auf einer Sektorgrenze")
        anzahl = (n + SEKTOR - 1) // SEKTOR
        try:
            self.proc.stdin.write(b"%d %d\n" % (byte // SEKTOR, anzahl))
            self.proc.stdin.flush()
            kopf = self.proc.stdout.read(4)
        except OSError:
            kopf = b""
        if len(kopf) != 4:
            raise RuntimeError("Die Disc wurde beim Lesen entfernt oder das Laufwerk abgezogen, nichts gesichert; "
                               "bitte noch einmal einlegen")
        k = struct.unpack("<I", kopf)[0]
        b = self.proc.stdout.read(k * SEKTOR)
        if k != anzahl:
            raise OSError("unlesbar")
        return b[:n]

    def zu(self):
        """Gibt das Laufwerk frei und wartet, bis der Mac die Disc wieder kennt."""
        if leser_aktiv.get(self.dev) is not self:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        for p in [p for p, d in direkt.items() if d[0] is self]:
            direkt.pop(p)
        for _ in range(40):
            if os.path.exists(self.dev):
                break
            time.sleep(0.5)
        leser_aktiv.pop(self.dev, None)


def lage(p):
    """[(Dateianfang, Byte auf der Disc, Länge)] der Stücke einer Datei auf der eingehängten Disc (F_LOG2PHYS_EXT)."""
    groesse, pos, erg = os.path.getsize(p), 0, []
    with open(p, "rb") as f:
        while pos < groesse:
            _, n, ort = struct.unpack("=Iqq", fcntl.fcntl(f.fileno(), 65, struct.pack("=Iqq", 0, groesse - pos, pos)))
            if n <= 0 or ort < 0 or ort % SEKTOR or (n % SEKTOR and pos + n < groesse):
                raise OSError("Lage der Datei unbekannt")
            n = min(n, groesse - pos)
            if erg and erg[-1][1] + erg[-1][2] == ort:
                erg[-1] = (erg[-1][0], erg[-1][1], erg[-1][2] + n)
            else:
                erg.append((pos, ort, n))
            pos += n
    return erg


def direkt_start(lw, dev, mp, dateien):
    """Stellt das Lesen der Dateien auf Direktleser um. Gibt ihn zurück, oder None, wenn das bei dieser Disc nicht geht.
    Stichproben vergleichen vorher den Dateianfang über beide Wege, damit nie an der falschen Stelle gelesen wird."""
    if not mp.startswith("/Volumes/") or not dateien:
        return None
    leser = None
    try:
        plan, proben = {}, {}
        for rel in dateien:
            p = os.path.join(mp, rel)
            plan[p] = (lage(p), os.path.getsize(p), os.stat(p))
        mit = [p for p in plan if plan[p][1] >= SEKTOR]
        for p in dict.fromkeys(mit[:3] + mit[len(mit) // 2:len(mit) // 2 + 1] + mit[-1:]):
            with Zugriff(lw), disc_oeffnen(p) as f:
                proben[p] = f.read(SEKTOR)
        if not proben:
            return None
        leser = Direktleser(lw, dev)
        for p, soll in proben.items():
            if leser.lies(plan[p][0][0][1], SEKTOR) != soll:
                raise OSError("Lage auf der Disc stimmt nicht")
        for p, (stuecke, groesse, st) in plan.items():
            direkt[p] = (leser, stuecke, groesse, st)
        return leser
    except (OSError, RuntimeError, struct.error) as e:
        notiz("Direktes Lesen nicht möglich (%s), lese über das Dateisystem." % e)
        if leser:
            leser.zu()
            for i in range(40):
                if os.path.isdir(mp):
                    break
                if i % 10 == 5:
                    sh_laufwerk(["diskutil", "mountDisk", dev])
                time.sleep(1)
            else:
                raise RuntimeError("Die Disc ließ sich nicht wieder einhängen; bitte noch einmal einlegen")
        return None


def datei_lesen(src, dst, geschrieben, fortschritt, stand=None):
    """Kopiert eine Datei von der Disc. Unlesbare Stellen werden übersprungen (siehe sicher_lesen)."""
    stand = stand or Lesestand()
    d = direkt.get(src)
    size = d[2] if d else os.path.getsize(src)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    geschrieben[dst] = (0, False)
    with open(os.devnull, "rb") if d else disc_oeffnen(src) as f, open(dst, "wb") as o:
        def lies(p, n):
            if d:
                b = b""
                for anfang, ort, laenge in d[1]:
                    if anfang <= p + len(b) < anfang + laenge and len(b) < n:
                        weg = p + len(b) - anfang
                        b += d[0].lies(ort + weg, min(n - len(b), laenge - weg))
                return b
            f.seek(p)
            return f.read(n)

        def schreib(b):
            o.write(b)
            o.flush()
            geschrieben[dst] = (o.tell(), False)
            fortschritt(len(b))
        schlecht = sicher_lesen(lies, size, schreib, stand)
        pos = o.tell()
    try:
        st = d[3] if d else os.stat(src)
        os.utime(dst, (st.st_atime, st.st_mtime))      # Datum der Disc-Datei behalten
    except OSError:
        pass
    geschrieben[dst] = (pos, True)
    return schlecht


# ---------------------------------------------------------------- Nicht finalisierte DVD-R
# Ein Camcorder schreibt auf eine DVD-R zuerst nur die Aufnahmen: je Aufnahme eine Spur mit der IFO-Datei und
# eine mit dem Video (VOB). Die erste Spur bleibt leer; erst beim Finalisieren schreibt er dort das Dateisystem
# und das Hauptmenü hinein. Ohne Dateisystem zeigt der Mac die Disc als leer. Das Programm liest die Spuren
# deshalb direkt und baut daraus die Dateien, die beim Finalisieren entstünden. Die Disc bleibt unverändert.
VOB_MAX = 524288                 # Sektoren je VOB-Datei (1 GiB), wie auf finalisierten Discs aufgeteilt


def spuren(lw):
    """Bespielte Spuren der Disc als [(erster Sektor, letzter Sektor, überschreibbar)]. Eine DVD-RW im Modus
    "restricted overwrite" hat nur eine Spur über die ganze Disc und meldet kein gültiges Ende der Aufnahme
    (lastRecordedAddress "not valid"); dann gilt der Bereich vor nextWritableAddress, und überschreibbar ist True."""
    out = sh_laufwerk(["drutil", "-drive", lw, "trackinfo"]).stdout
    erg = []
    for block in re.split(r"Track \d+ info:", out)[1:]:
        s = re.search(r"trackStartAddress:\s*(\d+)", block)
        e = re.search(r"lastRecordedAddress:\s*(\d+) \(valid\)", block)
        w = re.search(r"nextWritableAddress:\s*(\d+) \(valid\)", block)
        if not (s and re.search(r"blank:\s*false", block)):
            continue
        if e:
            erg.append((int(s.group(1)), int(e.group(1)), False))
        elif w and re.search(r"FP:\s*true", block) and int(w.group(1)) > int(s.group(1)):
            erg.append((int(s.group(1)), int(w.group(1)) - 1, True))
        elif not w and re.search(r"trackSize:\s*[1-9]", block):
            # DVD+RW: formatiert, meldet weder Ende noch nächste Schreibadresse; dann die ganze Spur
            # nach IFO-Dateien absuchen (ifo_suchen liest dafür nur den Anfang)
            erg.append((int(s.group(1)), int(re.search(r"trackSize:\s*(\d+)", block).group(1)) - 1, True))
    return erg


def ifo_suchen(f, start, ende, lw=None):
    """Sucht auf einer überschreibbaren DVD-RW die IFO der Aufnahmen, weil es dort keine Spur je Aufnahme gibt.
    Die erste IFO liegt in den ersten 64 MB des Bereichs, jede weitere kurz hinter dem Ende der vorigen Aufnahme
    (Ende laut IFO, Byte 0x0C; dazwischen liegt die Sicherungskopie BUP, die so übersprungen wird).
    Gibt die Sektoren der IFO zurück."""
    erg, pos, fenster, fehlzeit = [], start, 32768, 0
    while pos <= ende and fehlzeit < 2 * 60:
        bis, s, gefunden = min(ende, pos + fenster - 1), pos, None
        while s <= bis and gefunden is None and fehlzeit < 2 * 60:
            n, t = min(512, bis - s + 1), time.time()
            try:
                with Zugriff(lw):
                    os.lseek(f, s * SEKTOR, 0)
                    b = os.read(f, n * SEKTOR)
            except OSError:
                b = b""                   # unlesbares Stück überspringen
            if time.time() - t > LANGSAM:
                fehlzeit += time.time() - t
            for k in range(len(b) // SEKTOR):
                if b[k * SEKTOR:k * SEKTOR + 12] == b"DVDVIDEO-VTS":
                    gefunden = s + k
                    break
            s += n
        if gefunden is None:
            break
        try:
            os.lseek(f, gefunden * SEKTOR, 0)
            letzter = struct.unpack(">I", os.read(f, SEKTOR)[0x0C:0x10])[0]
        except (OSError, struct.error):
            letzter = 0
        erg.append(gefunden)
        if not 0 < letzter <= ende - gefunden:
            break                         # Ende der Aufnahme unbekannt, weitere IFO nicht sicher auffindbar
        pos, fenster = gefunden + letzter + 1, 4096
    return erg


def roh_lesen(f, start, anzahl, ziel, fs, geschrieben=None, stand=None):
    """Kopiert Sektoren direkt vom Laufwerk in eine Datei. Unlesbare Stellen werden übersprungen (siehe
    sicher_lesen). Mit geschrieben wird der Stand wie in datei_lesen gemeldet, damit die Umwandlung mitlaufen kann."""
    stand = stand or Lesestand()
    os.makedirs(os.path.dirname(ziel), exist_ok=True)
    if geschrieben is not None:
        geschrieben[ziel] = (0, False)
    with open(ziel, "wb") as o:
        def lies(p, n):
            if isinstance(f, Direktleser):
                return f.lies(start * SEKTOR + p, n)
            os.lseek(f, start * SEKTOR + p, 0)
            return os.read(f, n)

        def schreib(b):
            o.write(b)
            if geschrieben is not None:
                o.flush()
                geschrieben[ziel] = (o.tell(), False)
            fs(len(b))
        schlecht = sicher_lesen(lies, anzahl * SEKTOR, schreib, stand)
        pos = o.tell()
    if geschrieben is not None:
        geschrieben[ziel] = (pos, True)
    return schlecht


def udf_auslesen(dev, ziel, lw=None):
    """Liest eine UDF-Disc, die macOS nicht einhängt (z. B. DVD+RW im Paketschreibverfahren, UDF 2.01 mit
    "Sparable Partition", geschrieben von Windows oder Brennprogrammen), direkt vom Laufwerk. Kopiert alle Fotos
    und Videos nach ziel und gibt (relative Pfade, {Pfad: unlesbare Bytes}) zurück ([] ohne UDF oder ohne Medien).
    Unlesbare Stellen werden wie sonst übersprungen (sicher_lesen) und je Datei gezählt."""
    S, leser = SEKTOR, None
    f = os.open("/dev/r" + os.path.basename(dev), os.O_RDONLY)

    def rd(sec, n=1):
        t = time.time()
        try:
            with Zugriff(lw):
                if leser:
                    return leser.lies(sec * S, n * S)
                os.lseek(f, sec * S, 0)
                return os.read(f, n * S)
        except OSError:
            if n == 1 or time.time() - t > LANGSAM:
                return b"\0" * (n * S)
            return b"".join(rd(sec + i) for i in range(n))

    def tag(b):
        return struct.unpack("<H", b[:2])[0] if len(b) >= 2 else -1
    try:
        if b"NSR0" not in b"".join(rd(s)[:6] for s in range(16, 32)):
            return [], {}
        avdp = rd(256)
        if tag(avdp) != 2:
            return [], {}
        if re.match(r"/dev/disk\d+$", dev):       # ganze Disc: ab hier schnell am Mac vorbei lesen
            os.close(f)
            f = None
            try:
                leser = Direktleser(lw, dev)
                if leser.lies(256 * S, S) != avdp:
                    raise OSError("Lage stimmt nicht")
            except OSError as e:
                notiz("Direktes Lesen nicht möglich (%s)." % e)
                if leser:
                    leser.zu()
                leser = None
                f = os.open("/dev/r" + os.path.basename(dev), os.O_RDONLY)
        ml, mloc = struct.unpack("<II", avdp[16:24])
        p0, fsd_lb = None, 0
        for s in range(mloc, mloc + max(1, ml // S)):
            b = rd(s)
            if tag(b) == 5 and p0 is None:
                p0 = struct.unpack("<I", b[188:192])[0]
            elif tag(b) == 6:
                fsd_lb = struct.unpack("<I", b[252:256])[0]
            elif tag(b) == 8:
                break
        if p0 is None:
            return [], {}

        def lb(l, n=1):
            return rd(p0 + l, n)

        def eintrag(loc):
            b = lb(loc)
            t = tag(b)
            if t == 261:
                lea, lad = struct.unpack("<II", b[168:176])
                base = 176
            elif t == 266:
                lea, lad = struct.unpack("<II", b[208:216])
                base = 216
            else:
                return None
            art = struct.unpack("<H", b[34:36])[0] & 7
            groesse = struct.unpack("<Q", b[56:64])[0]
            ads = b[base + lea:base + lea + lad]
            if art == 3:
                return groesse, ads, True
            schritt = 8 if art == 0 else 16
            ext = []
            for i in range(0, len(ads) - schritt + 1, schritt):
                l, p = struct.unpack("<II", ads[i:i + 8])
                if l & 0x3FFFFFFF:
                    ext.append((p, l & 0x3FFFFFFF, l >> 30))
            return groesse, ext, False

        stand = Lesestand(lw)

        def zeit(b):
            """Änderungsdatum aus dem Dateieintrag, damit die Fotos ihr Datum behalten."""
            o = 84 if tag(b) == 261 else 92
            try:
                j, mo, d, h, mi, se = struct.unpack("<hBBBBB", b[o + 2:o + 9])
                return time.mktime((j, mo, d, h, mi, se, 0, 0, -1)) if j > 1980 else None
            except (struct.error, ValueError, OverflowError):
                return None

        def datei_kopieren(e, aus):
            """Schreibt den Dateiinhalt nach aus und gibt die Zahl der unlesbaren Bytes zurück."""
            groesse, ext, inline = e
            if inline:
                aus.write(ext[:groesse])
                return 0
            schlecht, rest = 0, groesse
            for p, l, typ in ext:
                n = min(l, rest)
                if n <= 0:
                    break
                if typ:                              # Bereich ist laut Dateisystem leer
                    aus.write(b"\0" * n)
                else:
                    def lies(pos, k, p=p):
                        if leser:
                            return leser.lies((p0 + p) * S + pos, k)
                        os.lseek(f, (p0 + p) * S + pos, 0)
                        return os.read(f, k)
                    schlecht += sicher_lesen(lies, (n + S - 1) // S * S, aus.write, stand)
                rest -= n
                aus.truncate(groesse - rest)
                aus.seek(groesse - rest)
            return min(schlecht, groesse) if not rest else schlecht + rest

        def inhalt(e):
            groesse, ext, inline = e
            if inline:
                return ext[:groesse]
            teile, rest = [], groesse
            for p, l, typ in ext:
                n = min(l, rest)
                if n <= 0:
                    break
                daten = b"\0" * n if typ else b""
                if not typ:
                    for k in range(0, n, 32 * S):     # in Blöcken zu 64 kB
                        m = min(32 * S, n - k)
                        daten += lb(p + k // S, (m + S - 1) // S)[:m]
                teile.append(daten)
                rest -= n
            return b"".join(teile)

        fsd = lb(fsd_lb)
        if tag(fsd) != 256:
            return [], {}
        wurzel = struct.unpack("<I", fsd[404:408])[0]
        gefunden, sonstige, besucht = [], [], set()

        def gehe(loc, pfad, tiefe):
            if loc in besucht or tiefe > 20:
                return
            besucht.add(loc)
            e = eintrag(loc)
            if not e:
                return
            d, i = inhalt(e), 0
            while i + 38 <= len(d) and tag(d[i:]) == 257:
                fc, lfi = d[i + 18], d[i + 19]
                p = struct.unpack("<I", d[i + 24:i + 28])[0]
                liu = struct.unpack("<H", d[i + 36:i + 38])[0]
                nm = d[i + 38 + liu:i + 38 + liu + lfi]
                i += (38 + liu + lfi + 3) // 4 * 4
                if fc & 8 or not nm:
                    continue          # Verweis auf den übergeordneten Ordner
                nm = nm[1:].decode("latin1") if nm[0] == 8 else nm[1:].decode("utf-16-be", "replace")
                nm = re.sub(r'[/:\x00-\x1f]', "-", nm)
                rel = os.path.join(pfad, nm) if pfad else nm
                if fc & 2:
                    gehe(p, rel, tiefe + 1)
                elif medienart(rel):
                    gefunden.append((rel, p))
                else:
                    sonstige.append(rel)
        gehe(wurzel, "", 0)
        notiz("### Direkt aus dem UDF-Dateisystem gelesen\nFotos und Videos: %d\n%s\nAndere Dateien: %d\n%s" % (
            len(gefunden), "\n".join(r for r, _ in gefunden), len(sonstige), "\n".join(sonstige)))
        erg, schaden = [], {}
        for i, (rel, p) in enumerate(gefunden):
            status["1lw%s" % lw] = "Laufwerk %s: Lese Dateien direkt %d/%d ..." % (lw, i + 1, len(gefunden))
            e = eintrag(p)
            if not e:                # Dateieintrag selbst unlesbar: als ganz fehlend melden, nicht verschweigen
                schaden[rel] = -1
                continue
            ziel_datei = os.path.join(ziel, rel)
            os.makedirs(os.path.dirname(ziel_datei), exist_ok=True)
            with open(ziel_datei, "wb") as o:
                n = datei_kopieren(e, o)
            if n:
                schaden[rel] = n
            t = zeit(lb(p))
            if t:
                os.utime(ziel_datei, (t, t))
            erg.append(rel)
        return erg, schaden
    finally:
        if leser:
            leser.zu()
        if f is not None:
            os.close(f)


def nicht_finalisiert_lesen(lw, dev, typ=""):
    """Bereitet das direkte Lesen vor. Gibt einen lokalen Ordner mit VIDEO_TS zurück, oder None mit Meldung,
    wenn die Disc leer ist oder kein Camcorder-Video enthält. Im Ordner liegen die IFO-Dateien vollständig;
    die VOB-Dateien haben schon ihre volle Größe, enthalten aber nur ihre ersten 2 MB (für den Vergleich mit
    einer früheren Fassung), der Rest sind Nullen. Wo die VOB-Dateien auf der Disc liegen, steht in roh_plan; gelesen werden sie
    erst in _disc_bearbeiten, zusammen mit der Umwandlung (roh_lesen mit geschrieben)."""
    sp = spuren(lw)
    if not sp:
        c = code("leer (keine Spur laut drutil)", lw)
        melde("Diese Disc ist LEER: Auf ihr wurde nie etwas aufgenommen. Die Disc wird ausgeworfen." + c, lw)
        hinweis("Die Disc ist leer." + c)
        return None
    if typ.startswith("CD"):       # eine CD ist nie eine Camcorder-DVD; "leer" wäre hier falsch
        mb = sum(e - s + 1 for s, e, _ in sp) * SEKTOR / 1e6
        c = code("Daten-CD mit %d MB lässt sich nicht einhängen, Spuren: %s\n%s"
                 % (mb, sp, sh_laufwerk(["diskutil", "list", dev]).stdout), lw)
        melde("Auf dieser CD sind Daten (%d MB), aber der Mac kann sie nicht öffnen. Es wurde NICHTS gesichert. Bitte "
              "die Disc aufheben." % mb + c, lw)
        hinweis("CD mit Daten nicht lesbar, bitte aufheben." + c)
        return None
    f = os.open("/dev/r" + os.path.basename(dev), os.O_RDONLY)
    try:
        dvd_rw = any(ro for _, _, ro in sp)
        anfaenge = []
        for start, ende, ro in sp:
            anfaenge += ifo_suchen(f, start, ende, lw) if ro else [start]
        if dvd_rw and not anfaenge:
            c = code("DVD-RW ohne IFO, Spuren: %s" % sp, lw)
            melde("Auf dieser DVD-RW wurde keine Aufnahme gefunden: Sie ist leer oder wurde im Camcorder "
                  "formatiert. Die Disc wird ausgeworfen." + c, lw)
            hinweis("Keine Aufnahme auf der DVD-RW." + c)
            return None
        titelsets = []                    # (IFO-Inhalt, erster VOB-Sektor, VOB-Sektoren)
        for start in anfaenge:
            try:
                os.lseek(f, start * SEKTOR, 0)
                kopf = os.read(f, SEKTOR)
                if kopf[:12] != b"DVDVIDEO-VTS":
                    continue
                letzter = struct.unpack(">I", kopf[0x1C:0x20])[0]
                if letzter > 1024:                  # eine echte IFO ist viel kleiner; Wert ist fehlerhaft
                    raise ValueError("IFO-Länge unplausibel (%d Sektoren)" % letzter)
                ifo = os.read(f, letzter * SEKTOR)
                if len(ifo) != letzter * SEKTOR:
                    raise ValueError("IFO unvollständig gelesen")
                ifo = kopf + ifo
                vob = start + struct.unpack(">I", ifo[0xC4:0xC8])[0]
                cadt = struct.unpack(">I", ifo[0xE0:0xE4])[0] * SEKTOR       # Zellen-Adresstabelle
                if not cadt or cadt + 8 > len(ifo):
                    raise ValueError("Inhaltsverzeichnis der Aufnahme unvollständig")
                ende = cadt + struct.unpack(">I", ifo[cadt + 4:cadt + 8])[0]
                n = max(struct.unpack(">I", ifo[o + 8:o + 12])[0] for o in range(cadt + 8, ende - 10, 12)) + 1
                if not cadt or vob + n - 1 > sp[-1][1]:
                    raise ValueError("Inhaltsverzeichnis der Aufnahme unvollständig")
                os.lseek(f, vob * SEKTOR, 0)
                if os.read(f, SEKTOR)[:4] != b"\x00\x00\x01\xba":
                    raise ValueError("kein MPEG-Video am Anfang der Aufnahme")
                titelsets.append((ifo, vob, n))
            except Exception as e:
                melde("Spur ab Sektor %d nicht verwertbar (%s)." % (start, e) + code("Spur ab Sektor %d: %s" % (start, e), lw), lw)
        if not titelsets:
            c = code("kein Camcorder-Video, Spuren: %s" % sp, lw)
            melde("Auf dieser Disc ist etwas gespeichert (%.2f GB), aber kein Camcorder-Video. Die Disc wird "
                  "ausgeworfen." % (sum(e - s + 1 for s, e, _ in sp) * SEKTOR / 1e9) + c, lw)
            hinweis("Keine Videos auf der Disc." + c)
            return None
        gesamt = sum(n for _, _, n in titelsets) * SEKTOR
        melde("Diese %s wurde im Camcorder nicht finalisiert. Sie wird ohne Finalisieren direkt gelesen "
              "(%d Aufnahme(n), %.1f GB, ca. %d min). Die Disc wird dabei nicht verändert."
              % ("DVD-RW" if dvd_rw else "DVD-R", len(titelsets), gesamt / 1e9, gesamt / 3e6 / 60 + 1), lw)
        ordner = os.path.join(ROOT, "_in_arbeit_unfinalisiert_lw%s_%d" % (lw, int(time.time())))
        os.makedirs(os.path.join(ordner, "VIDEO_TS"))
        plan = {}                         # VOB relativ zur Disc: (erster Sektor, Sektoren)
        for nr, (ifo, vob, n) in enumerate(titelsets, 1):
            with open(os.path.join(ordner, "VIDEO_TS", "VTS_%02d_0.IFO" % nr), "wb") as o:
                o.write(ifo)
            for k, s in enumerate(range(0, n, VOB_MAX), 1):
                rel = os.path.join("VIDEO_TS", "VTS_%02d_%d.VOB" % (nr, k))
                anzahl = min(VOB_MAX, n - s)
                plan[rel] = (vob + s, anzahl)
                p = os.path.join(ordner, rel)
                roh_lesen(f, vob + s, min(CHUNK // SEKTOR, anzahl), p, lambda n: None)   # Anfang für den Vergleich
                os.truncate(p, anzahl * SEKTOR)                                         # volle Größe, Rest leer
        roh_plan[ordner] = plan
        return ordner
    finally:
        os.close(f)


# ---------------------------------------------------------------- Ablauf je Disc
nacharbeit = []                  # Threads, die nach dem Auswerfen noch laufen
letzte = []                      # zuletzt bearbeitete Discs, für doppelseitige DVDs
LETZTE_DISC = os.path.join(ROOT, "letzte_disc.json")   # letzte fertige Disc, damit die Rückseite auch nach Neustart geht


def letzte_merken(e):
    """Speichert die zuletzt fertige Disc, damit ihre Rückseite auch nach einem Neustart angefügt werden kann."""
    if not (e.get("ok") and e.get("name") and e.get("ordner", "") and e["ordner"].startswith(ZIEL_DIR)):
        return
    try:
        with open(LETZTE_DISC + ".tmp", "w", encoding="utf-8") as f:
            json.dump({k: e.get(k) for k in ("name", "ordner", "mp4s")}, f, ensure_ascii=False, indent=1)
        os.replace(LETZTE_DISC + ".tmp", LETZTE_DISC)
    except Exception:
        pass


def letzte_laden():
    """Die zuletzt fertige Disc aus einem früheren Lauf, wenn ihr Ordner noch da ist, sonst None."""
    try:
        with open(LETZTE_DISC, encoding="utf-8") as f:
            d = json.load(f)
        if not os.path.isdir(d["ordner"]):
            return None
        e = threading.Event()
        e.set()
        mp4s = [m for m in d.get("mp4s") or [] if os.path.isfile(m)]
        return {"name": d["name"], "ordner": d["ordner"], "mp4s": mp4s, "fertig": e, "ok": True,
                "seite_b_da": os.path.isdir(os.path.join(d["ordner"], ORIGINAL_ORDNER, "Seite B"))}
    except Exception:
        return None
roh_plan = {}                    # je Arbeitsordner einer nicht finalisierten Disc: {VOB: (erster Sektor, Sektoren)}


def frage_name(vorschlag, info, partner):
    """Fragt nach dem Namen. Gibt (Name, ob es die Rückseite der vorigen DVD ist) zurück."""
    if partner and not partner.get("name"):    # vorige Disc hat (noch) keinen Namen, z. B. nach einem Fehler
        partner = None
    if partner and partner.get("seite_b_da"):  # vorige Disc hat schon eine Rückseite; sonst würde "Seite B" überschrieben
        partner = None
    if partner:
        text = ('%s\n\nIst das die RÜCKSEITE der vorigen DVD \\"%s\\"? Dann auf \\"Rückseite\\" klicken; '
                'beide Seiten werden zu einer Datei zusammengefügt.\n\nSonst eintragen, was auf der DVD steht '
                '(z. B. 2009 Geburtstag Anna), und auf \\"Neue DVD\\" klicken.' % (q(info), q(partner["name"])))
        knoepfe = 'buttons {"Rückseite", "Neue DVD"} default button "Neue DVD"'
    else:
        text = ('%s\n\nWas steht auf der DVD? Das wird der Name der Datei und des Ordners '
                '(z. B. 2009 Geburtstag Anna).' % q(info))
        knoepfe = 'buttons {"OK"} default button "OK"'
    hinweis("Bitte am Mac eintragen, was auf der DVD steht")
    r = dialog('set a to (display dialog "%s" default answer "%s" with title "DVD-Digitalisierung" %s '
               'giving up after 1800)\nreturn (button returned of a) & "|" & (text returned of a)'
               % (text, q(vorschlag), knoepfe))
    knopf, _, eingabe = (r or "|").partition("|")
    if not knopf:
        melde("Keine Antwort im Namensdialog (30 min gewartet). Die DVD wird unter \"%s\" gespeichert und kann "
              "später umbenannt werden." % vorschlag)
        eingabe = ""      # angefangene Eingabe nicht verwenden, wie gemeldet gilt der Vorschlag
    if knopf == "Rückseite" and partner:
        return partner["name"], True
    # Zeichen, die in Datei- und Ordnernamen auf Netzlaufwerken und unter Windows nicht gehen, sowie [ ] wegen glob
    name = re.sub(r'[/:\\\x00-\x1f*?"<>|\[\]]', "-", eingabe.strip()).strip(" .")
    return (name or vorschlag), False


roh_zeit = {}                    # Arbeitsordner einer direkt gelesenen, finalisierten DVD -> Datum der Disc (Sekunden)


def dvd_direkt_vorbereiten(lw, dev):
    """Wie nicht_finalisiert_lesen, aber für eine finalisierte DVD-Video, an der sich das Laufwerk aufgehängt hat: liest
    das Inhaltsverzeichnis (ISO 9660) mit dvdlese, ohne dass macOS die Disc einhängt. None ohne VIDEO_TS."""
    ordner = os.path.join(ROOT, "_in_arbeit_direkt_lw%s_%d" % (lw, int(time.time())))
    leser, fertig = Direktleser(lw, dev), False

    def lies(sektor, groesse):
        b = b""
        while len(b) < groesse:
            b += leser.lies(sektor * SEKTOR + len(b), min(LESEBLOCK, (groesse - len(b) + SEKTOR - 1) // SEKTOR * SEKTOR))
        return b[:groesse]

    def eintraege(sektor, groesse):
        b, o, erg = lies(sektor, groesse), 0, {}
        while o < len(b):
            n = b[o]
            if n < 34:                       # Rest des Sektors ist leer
                o = (o // SEKTOR + 1) * SEKTOR
                continue
            e = b[o:o + n]
            name = e[33:33 + e[32]].decode("latin1").split(";")[0].rstrip(".").upper()
            erg[name] = (struct.unpack("<I", e[2:6])[0], struct.unpack("<I", e[10:14])[0], e[18:24])
            o += n
        return erg
    try:
        kopf = lies(16, SEKTOR)
        if kopf[1:6] != b"CD001":
            return None
        vts = eintraege(*struct.unpack("<I4xI", kopf[158:170])).get("VIDEO_TS")
        if not vts:
            return None
        dateien = {n: e for n, e in eintraege(vts[0], vts[1]).items() if re.match(r"(VIDEO_TS|VTS_\d\d_\d)\.(IFO|BUP|VOB)$", n)}
        os.makedirs(os.path.join(ordner, "VIDEO_TS"))
        plan, zeit = {}, None
        for n, (sektor, groesse, d) in sorted(dateien.items()):
            p, rel = os.path.join(ordner, "VIDEO_TS", n), os.path.join("VIDEO_TS", n)
            if n.endswith(".VOB"):           # wie oben: nur der Anfang für den Vergleich, der Rest folgt beim Umwandeln
                plan[rel] = (sektor, (groesse + SEKTOR - 1) // SEKTOR)
                b = b""
                try:
                    while re.search(r"_[1-9]\.VOB$", n) and len(b) < min(CHUNK, groesse):
                        b += leser.lies(sektor * SEKTOR + len(b), min(LESEBLOCK, min(CHUNK, groesse) - len(b)))
                except OSError:
                    pass
            else:
                try:
                    b = lies(sektor, groesse)
                except OSError:              # IFO und BUP haben denselben Inhalt und liegen weit auseinander
                    zwilling = dateien.get(n[:-3] + ("BUP" if n.endswith("IFO") else "IFO"))
                    try:
                        b = lies(zwilling[0], zwilling[1])
                    except (OSError, TypeError):
                        continue
            with open(p, "wb") as o:
                o.write(b)
            os.truncate(p, groesse)
            try:
                zeit = zeit or time.mktime((1900 + d[0], d[1], d[2], d[3], d[4], d[5], 0, 0, -1))
                os.utime(p, (zeit, zeit))
            except (ValueError, OverflowError):
                pass
        roh_plan[ordner] = plan
        if zeit:
            roh_zeit[ordner] = zeit
        fertig = True
        return ordner
    finally:
        leser.zu()
        if not fertig:
            shutil.rmtree(ordner, ignore_errors=True)


def direkt_bearbeiten(lw):
    """Zweiter Anlauf für eine Disc, an der das Laufwerk hing: alles über dvdlese, macOS hängt die Disc nicht ein."""
    sl, dev, roh = "1lw%s" % lw, None, None
    tmp = os.path.join(ROOT, "_udf_lw%s" % lw)
    status[sl] = "Laufwerk %s: Laufwerk startet neu ..." % lw
    for _ in range(60):
        if neu_angemeldet.get(lw) is False:
            raise RuntimeError("Das Laufwerk hängt und ließ sich nicht neu starten; bitte das USB-Kabel ab- und wieder anstecken")
        if neu_angemeldet.get(lw):
            try:
                dev = disc_status(lw)[1]
            except LaufwerkHaengt:
                pass
            if dev:
                break
        time.sleep(1)
    if not dev:
        raise RuntimeError("Das Laufwerk meldet nach dem Neustart keine Disc; bitte die Disc noch einmal einlegen")
    try:
        status[sl] = "Laufwerk %s: Lese Inhaltsverzeichnis direkt ..." % lw
        roh = dvd_direkt_vorbereiten(lw, dev)
        art, alle, videos = disc_inhalt(roh) if roh else (None, [], [])
        if art == "DVD-Video":
            return _disc_bearbeiten(lw, dev, sl, roh, art, alle, videos, roh)
        shutil.rmtree(tmp, ignore_errors=True)
        udf, schaden = udf_auslesen(dev, tmp, lw)
        if udf:
            melde("%d Fotos/Videos wurden direkt vom Laufwerk gelesen." % len(udf), lw)
            return daten_disc(lw, dev, sl, tmp, udf, schaden=schaden)
        c = code("Laufwerk hing, danach weder DVD-Video noch UDF direkt lesbar", lw)
        melde("Diese Disc ist beschädigt, und ihr Inhalt ließ sich nicht lesen. Es wurde NICHTS gesichert. Bitte die Disc "
              "aufheben." + c, lw)
        hinweis("Disc beschädigt, nichts gesichert, bitte aufheben." + c)
        auswerfen(lw, dev)
    finally:
        if roh:
            shutil.rmtree(roh, ignore_errors=True)
            roh_plan.pop(roh, None)
            roh_zeit.pop(roh, None)
        shutil.rmtree(tmp, ignore_errors=True)


def disc_bearbeiten(lw, typ, dev):
    with lock:
        reset_erlaubt.add(lw)
    try:
        try:
            return _disc_erkennen(lw, typ, dev)
        except Exception:
            if lw not in neu_angemeldet:
                raise
        finally:
            with lock:
                reset_erlaubt.discard(lw)
        return direkt_bearbeiten(lw)
    finally:
        p = neu_angemeldet.pop(lw, None)
        if p:
            p.stdin.close()


def _disc_erkennen(lw, typ, dev):
    sl = "1lw%s" % lw
    status[sl] = "Laufwerk %s: Disc wird geöffnet ..." % lw
    mps = mountpoints(dev)
    pruefe_neu_angemeldet(lw)
    andere = inhalt_schreiben(lw, dev, typ, mps)
    pruefe_neu_angemeldet(lw)
    inhalte = [(m,) + disc_inhalt(m) for m in mps]
    daten = [x for x in inhalte if x[1] == "Daten-Disc"]
    haupt = next((x for x in inhalte if x[1] in ("DVD-Video", "DVD-VR")), None)
    if andere and (daten or haupt):
        melde("Neben den Fotos und Videos sind andere Dateien auf der Disc, die NICHT gesichert werden: %s. Die Namen stehen "
              "in disc_inhalte/%s." % (", ".join("%s %d" % kv for kv in sorted(andere.items(), key=lambda kv: -kv[1])[:10]),
                                       os.path.basename(faden.inhalt or "")), lw)
    if daten and not haupt:                  # eine CD mit mehreren Brennvorgängen kann mehrfach eingehängt sein
        for i, (m, _, alle, _) in enumerate(daten):
            daten_disc(lw, dev, sl, m, alle, auswerfen_danach=i == len(daten) - 1)
        return
    if mps and not haupt and andere_dateien_melden(lw, dev, mps):
        return
    mp, art, alle, videos = haupt or (mps[0] if mps else None, None, [], [])
    if art in ("DVD-Video", "DVD-VR"):      # z. B. Fotos neben VIDEO_TS (Diashow-DVD): erst diese sichern
        extra = medien_liste(mp, ohne=("VIDEO_TS", "AUDIO_TS", "DVD_RTAV"))
        if extra:
            daten_disc(lw, dev, sl, mp, extra, auswerfen_danach=False)
    roh = None
    if not mp:
        # UDF-Disc, die macOS nicht einhängt (z. B. Foto-DVD+RW aus Windows): Fotos und Videos direkt lesen
        tmp = os.path.join(ROOT, "_udf_lw%s" % lw)
        shutil.rmtree(tmp, ignore_errors=True)
        status[sl] = "Laufwerk %s: Lese Dateisystem direkt ..." % lw
        try:
            udf, schaden = [], {}
            # Bei einer CD liegt das Dateisystem in einem Teilbereich (disk4s1), bei einer DVD auf der ganzen Disc
            for d in [dev] + sorted(glob.glob(dev + "s[0-9]*")):
                try:
                    udf, schaden = udf_auslesen(d, tmp, lw)
                except OSError:
                    continue
                if udf:
                    break
        except Exception as e:
            udf = []
            melde("Direktes Lesen des Dateisystems fehlgeschlagen: %r" % e, lw)
        if udf:
            melde("Diese Disc lässt sich nicht einhängen; %d Fotos/Videos wurden direkt vom Laufwerk gelesen." % len(udf), lw)
            try:
                return daten_disc(lw, dev, sl, tmp, udf, schaden=schaden)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(tmp, ignore_errors=True)
    if not art:       # kein Dateisystem oder keine Videos: leer, nicht finalisiert oder Daten ohne Video
        roh = nicht_finalisiert_lesen(lw, dev, typ)
        if not roh:
            alte_aufnahmen.nur_alte(lw, dev, typ)
            return auswerfen(lw, dev)
        mp = roh
        art, alle, videos = disc_inhalt(mp)
    try:
        return _disc_bearbeiten(lw, dev, sl, mp, art, alle, videos, roh)
    finally:
        if roh:
            shutil.rmtree(roh, ignore_errors=True)
            roh_plan.pop(roh, None)


def _disc_bearbeiten(lw, dev, sl, mp, art, alle, videos, roh):
    groesse = max(sum(os.path.getsize(os.path.join(mp, p)) for p in alle), 1)
    try:
        if roh and roh not in roh_zeit:       # nicht finalisierte Disc: kein Datum vorhanden, das Dateidatum wäre heute
            raise OSError
        zeit = os.path.getmtime(os.path.join(mp, videos[0]))
        datum = time.strftime("%Y-%m-%d", time.localtime(zeit))
    except OSError:
        zeit, datum = None, ""
    melde("%s erkannt (%.1f GB, Datum auf der Disc: %s)." % (art, groesse / 1e9, datum or "unbekannt"), lw)
    status[sl] = "Laufwerk %s: Disc wird geprüft ..." % lw
    frueher_ordner, frueher_originale = fassung_mit_luecken(mp, videos, lw)
    with lock:                    # ab hier wird gelesen und gespeichert, ein Neustart des Laufwerks würde das abbrechen
        erkennung = lw in reset_erlaubt
        reset_erlaubt.discard(lw)
    if erkennung:
        pruefe_neu_angemeldet(lw)
    # Wurde diese Disc damals mit unlesbaren Stellen gesichert (z. B. vor dem Reinigen), wird sie neu gelesen,
    # auch wenn Größe und Anfang der Dateien gleich sind; die Nullen der unlesbaren Stellen sieht der Vergleich nicht
    # Eine Rückseite steht mit ihrem eigenen Ordner "DVD/Seite B" in der Liste, die Vorderseite mit dem MP4-Ordner
    seite_b = bool(frueher_originale) and os.path.basename(frueher_originale) == "Seite B"
    alt_unlesbar = lesefehler_laden().get(frueher_originale if seite_b else frueher_ordner, 0) if frueher_ordner else 0
    if alt_unlesbar:
        melde("Diese DVD ist schon gesichert (\"%s\"), wurde damals aber mit %d kB unlesbaren Stellen gelesen. "
              "Sie wird noch einmal gelesen. Ist das Ergebnis besser, ersetzt es die alte Fassung."
              % (frueher_ordner.replace(ZIEL_DIR + "/", ""), alt_unlesbar // 1024), lw)
    else:
        melde("Die DVD wird jetzt gesichert.", lw)
    frei = shutil.disk_usage(ROOT).free
    if frei < groesse * 3 + 3e9:       # Arbeitskopie, MP4 und fertige Ablage
        melde("Auf dem Mac ist zu wenig Speicher frei (%.0f GB). Bitte Platz schaffen. Die Disc wird ausgeworfen."
              % (frei / 1e9), lw)
        return auswerfen(lw, dev)

    ordner = os.path.join(ROOT, "_in_arbeit_laufwerk%s_%d" % (lw, int(time.time())))
    os.makedirs(os.path.join(ordner, "disc"))
    ergebnis = {"ersetzen": (frueher_ordner, alt_unlesbar, seite_b) if alt_unlesbar else None}
    info = "%s, %.1f GB, Datum auf der Disc: %s.\nDas Lesen läuft schon." % (art, groesse / 1e9, datum or "unbekannt")
    partner = letzte[-1] if letzte else letzte_laden()     # nach einem Neustart: letzte Disc des vorigen Laufs
    eintrag = {"name": None, "ordner": None, "mp4s": [], "fertig": threading.Event(), "ok": False}
    letzte.append(eintrag)
    gestartet, leser = False, None
    try:

        def fragen():
            if alt_unlesbar:      # Name steht schon fest: der Ordner der früheren Fassung
                n = re.sub(r" \(Video\)( \d+)?$", "", os.path.basename(frueher_ordner))
                eintrag.update(name=n, seite_b_da=True)     # keine Rückseite an eine neu gelesene Disc
                ergebnis.update(name=n, rueckseite=False)
                return
            with dialoglock:      # nacheinander fragen, damit die vorige Disc ihren Namen schon hat
                n, rs = frage_name("DVD %s" % (datum or "ohne Datum"), info, partner)
                eintrag["name"] = n
                eintrag["seite_b_da"] = rs      # eine Rückseite bekommt keine weitere Rückseite
            ergebnis.update(name=n, rueckseite=rs)
            if rs:
                melde("Wird als Rückseite von \"%s\" mit dieser zusammengefügt." % n, lw)
        frage = threading.Thread(target=fragen, daemon=True)
        frage.start()

        # Titel vorbereiten; IFO-Dateien zuerst lesen, damit die Umwandlung sofort mitlaufen kann
        geschrieben, gelesen, t0 = {}, [0], time.time()
        verlauf = [(t0, 0)]       # Stand der letzten 15 s, damit das aktuelle Tempo angezeigt wird, nicht der Mittelwert

        def fs(n):
            gelesen[0] += n
            jetzt = time.time()
            if jetzt - verlauf[-1][0] >= 1 or n > SPRUNG_MIN:
                # Übersprungenes zählt nicht als gelesen: nach einer Lücke beginnt die Messung neu
                if n > SPRUNG_MIN:
                    verlauf[:] = [(jetzt, gelesen[0])]
                else:
                    verlauf.append((jetzt, gelesen[0]))
                while len(verlauf) > 2 and jetzt - verlauf[0][0] > 15:
                    verlauf.pop(0)
            dt = jetzt - verlauf[0][0]
            rate = (gelesen[0] - verlauf[0][1]) / dt if dt >= 1 else 3e6      # 3 MB/s ist der übliche Wert
            status[sl] = "Laufwerk %s: Lese DVD %d %% (%.1f MB/s, noch ca. %s min)%s" % (
                lw, 100 * gelesen[0] / groesse, rate / 1e6, mmss((groesse - gelesen[0]) / max(rate, 1)),
                ", %d unlesbare Stelle(n) übersprungen" % stand.stellen if stand.stellen else "")
        stand = Lesestand(lw)                     # gilt für die ganze Disc
        spaet = [p for p in roh_plan.get(roh, ()) if p not in videos]      # Menüs: erst nach den Videos lesen
        klein = [p for p in alle if p not in videos and p not in spaet]
        schlecht = 0
        belegt = alte_aufnahmen.belegt_von(lw, mp, roh_plan.get(roh))      # None: keine Suche nach alten Aufnahmen
        if not roh:
            leser = direkt_start(lw, dev, mp, alle)
        for rel in klein:
            schlecht += datei_lesen(os.path.join(mp, rel), os.path.join(ordner, "disc", rel), geschrieben, fs, stand)
        titel = titel_bilden(ordner, art, videos, "_titel", zeit)
        stroeme = []
        for t in titel:
            if art == "DVD-Video":
                stroeme.append(Strom(t, geschrieben))
        rohf = None
        if roh:
            try:
                rohf = leser = Direktleser(lw, dev)
                start = roh_plan[roh][videos[0]][0]
                # Bei einer finalisierten DVD steht die Lage im Inhaltsverzeichnis, und der Anfang kann zerkratzt sein
                if roh not in roh_zeit and leser.lies(start * SEKTOR, SEKTOR)[:4] != b"\x00\x00\x01\xba":
                    raise OSError("Lage stimmt nicht")
            except OSError as e:
                notiz("Direktes Lesen nicht möglich (%s)." % e)
                if leser:
                    leser.zu()
                leser, rohf = None, os.open("/dev/r" + os.path.basename(dev), os.O_RDONLY)
        try:
            for rel in videos + spaet:
                if roh:       # nicht finalisiert: direkt vom Laufwerk, die Umwandlung läuft wie sonst mit
                    start, anzahl = roh_plan[roh][rel]
                    schlecht += roh_lesen(rohf, start, anzahl, os.path.join(ordner, "disc", rel), fs, geschrieben,
                                          stand)
                    if zeit:
                        os.utime(os.path.join(ordner, "disc", rel), (zeit, zeit))
                else:
                    schlecht += datei_lesen(os.path.join(mp, rel), os.path.join(ordner, "disc", rel), geschrieben, fs,
                                            stand)
                if disc_weg(dev, mp):     # sonst käme der ungelesene Rest als Nullen in den Ordner Output
                    raise RuntimeError("Die Disc wurde beim Lesen entfernt oder das Laufwerk abgezogen, "
                                       "nichts gesichert; bitte noch einmal einlegen")
        except Exception:
            for rel in videos:     # alle als beendet markieren, auch die gerade gelesene, sonst wartet Strom ewig
                dst = os.path.join(ordner, "disc", rel)
                geschrieben[dst] = (geschrieben.get(dst, (0, False))[0], True)
            for s in stroeme:
                try:
                    s.proc.kill()
                except Exception:
                    pass
            raise
        finally:
            if leser:
                leser.zu()
            elif rohf is not None:
                os.close(rohf)
        dt = time.time() - t0
        if belegt is not None:
            def name_alt():
                frage.join()
                return (ergebnis.get("name") or "DVD ohne Datum") + " - alte Aufnahme"
            alte_aufnahmen.retten(lw, dev, belegt, name_alt)
        melde("DVD gelesen in %s min (%.1f MB/s). Sie wird ausgeworfen, die nächste kann hinein." % (
            mmss(dt), groesse / 1e6 / max(dt, 1)), lw)
        if schlecht:
            if stand.aufgegeben:
                was = ("Die Disc ist stark beschädigt: Nach %d min Warten an unlesbaren Stellen wurde der Rest nicht "
                       "mehr gelesen (%d MB fehlen). Gesichert ist alles davor."
                       % (stand.fehlzeit // 60, schlecht // 1024 // 1024))
            else:
                was = ("%d unlesbare Stelle(n) (Kratzer oder Schmutz) wurden übersprungen, zusammen %.1f MB. "
                       "Das Video hat dort kurze Aussetzer." % (stand.stellen, schlecht / 1024 / 1024))
            melde("Achtung: " + was + " Tipp: die Disc mit einem weichen Tuch gerade von innen nach außen reinigen "
                  "und nach der Meldung FERTIG noch einmal einlegen; ist das Ergebnis besser, ersetzt es die alte "
                  "Fassung." + code("%d kB unlesbar, %d Stellen, %d s Wartezeit an Fehlern%s"
                                    % (schlecht // 1024, stand.stellen, stand.fehlzeit,
                                       ", Rest aufgegeben" if stand.aufgegeben else ""), lw), lw)
        auswerfen(lw, dev)
        hinweis("DVD gelesen, die nächste kann hinein")
        status[sl] = "Laufwerk %s: bereit für die nächste DVD" % lw
        th = threading.Thread(target=mit_notiz(abschliessen), args=(lw, ordner, art, videos, titel, stroeme, frage, ergebnis,
                                                         datum, schlecht, partner, eintrag), daemon=True)
        th.start()
        with lock:
            nacharbeit.append(th)
        gestartet = True
    finally:
        if leser:
            leser.zu()
        if not gestartet:     # Fehler beim Lesen: Eintrag freigeben, sonst wartet eine folgende Rückseite ewig
            eintrag["fertig"].set()
            shutil.rmtree(ordner, ignore_errors=True)
            with lock:
                if eintrag in letzte:
                    letzte.remove(eintrag)


def abschliessen(lw, ordner, art, videos, titel, stroeme, frage, ergebnis, datum, schlecht, partner, eintrag):
    try:
        _abschliessen(lw, ordner, art, videos, titel, stroeme, frage, ergebnis, datum, schlecht, partner, eintrag)
    finally:
        eintrag["fertig"].set()
        letzte_merken(eintrag)


def _abschliessen(lw, ordner, art, videos, titel, stroeme, frage, ergebnis, datum, schlecht, partner, eintrag):
    sl = "2job%d" % int(time.time() * 1000)
    status[sl] = "Warte auf den Namen der DVD ..."
    frage.join()
    name = ergebnis.get("name") or "DVD %s" % (datum or "ohne Datum")
    kurz, ziel_lokal = name[:30], ordner
    try:
        status[sl] = "%s: Umwandlung wird abgeschlossen ..." % kurz
        ok_alle, ergebnisse, ergaenzt = True, [], set()
        if ergebnis.get("ersetzen") and schlecht:      # Lücken mit der alten Fassung im Ordner Output füllen
            alt_ordner, _, seite_b = ergebnis["ersetzen"]
            basis = os.path.join(alt_ordner, ORIGINAL_ORDNER, "Seite B") if seite_b else os.path.join(alt_ordner, ORIGINAL_ORDNER)
            for v in videos:
                neu = os.path.join(ordner, "disc", v)
                for s in stroeme:                       # erst zu Ende umwandeln lassen, die Datei wird noch gelesen
                    if neu in s.t.dateien:
                        s.th.join()
                n = luecken_fuellen(neu, os.path.join(basis, os.path.relpath(ablage_rel(v), ORIGINAL_ORDNER)))
                if n:
                    schlecht = max(0, schlecht - n)
                    ergaenzt.add(neu)
                    melde("%s: %d kB, die diesmal unlesbar waren, aus der alten Fassung ergänzt." % (os.path.basename(v), n // 1024))
        for t in titel:
            s = next((s for s in stroeme if s.t is t), None)
            ok = s.fertig() if s else False
            if ergaenzt & set(t.dateien):               # mit den ergänzten Stellen neu umwandeln
                ok = False
            if not ok:
                ok, _ = nachtraeglich_umwandeln(t, sl, "%s: Wandle um" % kurz)
            ok_alle = ok_alle and ok
            ergebnisse.append((t, ok))
        # endgültige Namen vergeben
        n = len(titel)
        paare = []                                   # (Pfad des Originals auf der Disc, MP4-Dateiname)
        disc = os.path.join(ordner, "disc")
        for k, (t, ok) in enumerate(ergebnisse):
            neu = name + (" - Teil %d" % (k + 1) if n > 1 else "") + ("" if ok else " (FEHLER)") + ".mp4"
            paare += [(os.path.relpath(v, disc), neu if ok else "") for v in t.dateien]
            if os.path.exists(t.ziel):
                os.replace(t.ziel, os.path.join(ordner, neu))
                if t.zeit:
                    os.utime(os.path.join(ordner, neu), (t.zeit, t.zeit))    # Datum der Disc übernehmen
            if t.kapitel and os.path.exists(t.kapitel):
                os.remove(t.kapitel)
        with lock:       # zwei Laufwerke mit gleichem Namen dürfen nicht denselben Ordner bekommen
            ziel_lokal, i = os.path.join(ROOT, name), 2
            while os.path.exists(ziel_lokal):
                ziel_lokal, i = os.path.join(ROOT, "%s (%d)" % (name, i)), i + 1
            os.rename(ordner, ziel_lokal)
        with open(os.path.join(ziel_lokal, "info.json"), "w", encoding="utf-8") as f:
            json.dump({"name": name, "art": art, "datum_disc": datum, "unlesbare_bytes": schlecht,
                       "ok": ok_alle, "zeit": time.strftime("%Y-%m-%d %H:%M")}, f, ensure_ascii=False, indent=1)
        if not ok_alle:
            zuordnung([("FEHLER", os.path.join(ziel_lokal, "disc", v), os.path.join(ziel_lokal, m) if m else "",
                        "liegt zur Prüfung im Ordner Protokolle") for v, m in paare])
            c = code("Umwandlung unvollständig: %s, Ordner %s" % (name, ziel_lokal))
            melde("PROBLEM: \"%s\" ließ sich nicht vollständig umwandeln. Die Dateien liegen zur Prüfung in "
                  "Protokolle > %s." % (name, os.path.basename(ziel_lokal)) + c)
            hinweis("Problem bei: " + name + "." + c)
            return
        if ergebnis.get("ersetzen") or ergebnis.get("rueckseite"):
            ziel_bereit(sl)
        if ergebnis.get("ersetzen"):
            alt_ordner, alt_unlesbar, seite_b = ergebnis["ersetzen"]
            if schlecht >= alt_unlesbar:
                zuordnung([("schon gesichert", os.path.join(alt_ordner, ablage_rel(v)), "",
                            "neu gelesen, aber nicht besser (%d kB statt %d kB unlesbar); alte Fassung bleibt"
                            % (schlecht // 1024, alt_unlesbar // 1024)) for v, m in paare])
                shutil.rmtree(ziel_lokal, ignore_errors=True)
                eintrag.update(ordner=alt_ordner, ok=True)
                melde("\"%s\" neu gelesen, aber nicht besser als die Fassung im Ordner Output (%d kB statt %d kB unlesbar). "
                      "Die alte Fassung bleibt." % (name, schlecht // 1024, alt_unlesbar // 1024))
                hinweis("Nicht besser als vorher: " + name)
                return
            if (seite_b_ersetzen if seite_b else fassung_ersetzen)(alt_ordner, ziel_lokal, paare, schlecht, alt_unlesbar, sl, kurz):
                shutil.rmtree(ziel_lokal, ignore_errors=True)
                eintrag.update(ordner=alt_ordner, ok=True)
                melde("FERTIG: \"%s\" neu gelesen (%d kB statt %d kB unlesbar) und im Ordner Output ersetzt."
                      % (name, schlecht // 1024, alt_unlesbar // 1024))
                hinweis("Fertig, alte Fassung ersetzt: " + name)
                return
            melde("\"%s\" ist jetzt besser gelesen, aber der frühere Ordner ist zusammengesetzt (Teile oder "
                  "Rückseite). Die neue Fassung kommt in einen eigenen Ordner daneben; die alte kann danach gelöscht "
                  "werden." % name)
        if ergebnis.get("rueckseite") and partner:
            status[sl] = "%s: Warte auf die Vorderseite ..." % kurz
            partner["fertig"].wait()
            if partner.get("ok") and partner.get("ordner"):
                ziel, wohin = rueckseite_anfuegen(partner, ziel_lokal, sl, kurz)
                lesefehler_setzen(os.path.join(ziel, ORIGINAL_ORDNER, "Seite B"), schlecht)
                a_mp4 = partner["mp4s"][0] if partner["mp4s"] else ""
                zuordnung([("OK", os.path.join(ziel, ORIGINAL_ORDNER, "Seite B", os.path.relpath(ablage_rel(v), ORIGINAL_ORDNER)), wohin.get(m, ""),
                            "Rückseite" + (", mit Vorderseite zusammengefügt" if wohin.get(m) == a_mp4 else ""))
                           for v, m in paare])
                shutil.rmtree(ziel_lokal, ignore_errors=True)
                eintrag.update(ordner=ziel, ok=True, mp4s=list(partner["mp4s"]))
                melde("FERTIG: Rückseite von \"%s\" ist angefügt, in \"%s\"." % (name, ziel.replace(ZIEL_DIR + "/", "")))
                hinweis("Fertig, beide Seiten zusammen: " + name)
                return
            melde("Die Vorderseite von \"%s\" ist nicht fertig geworden; die Rückseite wird einzeln gespeichert." % name)
            name = name + " - Seite B"
            for p in glob.glob(os.path.join(glob.escape(ziel_lokal), "*.mp4")):
                os.replace(p, os.path.join(ziel_lokal, os.path.basename(p)[:-4] + " - Seite B.mp4"))
            paare = [(v, m[:-4] + " - Seite B.mp4" if m else m) for v, m in paare]
        ziel = ablegen(ziel_lokal, {"name": name, "datum": datum, "paare": [(v, m, "") for v, m in paare],
                                    "schlecht": None if ergebnis.get("rueckseite") else schlecht}, sl)
        eintrag.update(ordner=ziel, ok=True, mp4s=sorted(glob.glob(os.path.join(glob.escape(ziel), "*.mp4"))))
        melde("FERTIG: \"%s\" liegt jetzt im Ordner Output in \"%s\"." % (name, ziel.replace(ZIEL_DIR + "/", "")))
        hinweis("Fertig: " + name)
    except Exception as e:
        c = code("Ausnahme bei %s: %s" % (name, e))
        melde("PROBLEM bei \"%s\": %s. Die Dateien bleiben auf dem Mac in %s.%s" % (name, e, ziel_lokal, (
            " Der nächste Start versucht das Ablegen noch einmal." if os.path.exists(os.path.join(ziel_lokal, AUFTRAG)) else "")) + c)
        hinweis("Problem bei: " + name + "." + c)
    finally:
        status.pop(sl, None)


def luecken_fuellen(neu, alt):
    """Füllt Sektoren, die in neu nur Nullen enthalten, mit den Daten der alten Fassung derselben Datei. Gibt die Zahl
    der gefüllten Bytes zurück. So geht keine Stelle verloren, die nur der frühere Lesevorgang geschafft hat."""
    if not os.path.isfile(alt) or os.path.getsize(alt) != os.path.getsize(neu):
        return 0
    leer, gefuellt = bytes(SEKTOR), 0
    with open(neu, "r+b") as n:
        with open(alt, "rb") as a:
            pos = 0
            for block in iter(lambda: n.read(CHUNK), b""):
                if leer in block:
                    a.seek(pos)
                    b, neu_block = a.read(len(block)), bytearray(block)
                    for i in range(0, len(block), SEKTOR):
                        if not any(block[i:i + SEKTOR]) and any(b[i:i + SEKTOR]):
                            neu_block[i:i + SEKTOR] = b[i:i + SEKTOR]
                            gefuellt += len(b[i:i + SEKTOR])
                    if neu_block != block:
                        n.seek(pos)
                        n.write(neu_block)
                pos += len(block)
                n.seek(pos)
    return gefuellt


def fassung_ersetzen(alt_ordner, ziel_lokal, paare, schlecht, alt_unlesbar, sl, kurz):
    """Ersetzt MP4 und Originale im fertigen Ordner durch die neu gelesene Fassung. Nur im einfachen Fall (gleiche
    MP4-Namen, keine Teile, keine Rückseite); sonst False, und nichts wird verändert."""
    neu_mp4 = sorted(os.path.basename(p) for p in glob.glob(os.path.join(glob.escape(ziel_lokal), "*.mp4")))
    alt_mp4 = sorted(os.path.basename(p) for p in glob.glob(os.path.join(glob.escape(alt_ordner), "*.mp4"))
                     if not p.endswith("-converted.mp4"))
    if not neu_mp4 or neu_mp4 != alt_mp4 or os.path.isdir(os.path.join(alt_ordner, ORIGINAL_ORDNER, "Seite B")) \
            or glob.glob(os.path.join(glob.escape(alt_ordner), "Teil *")):
        return False
    dateien = [(os.path.join(ziel_lokal, m), m) for m in neu_mp4] + originale(ziel_lokal)
    for i, (p, rel) in enumerate(dateien):
        status[sl] = "%s: Ersetze die alte Fassung im Ordner Output (%d von %d) ..." % (kurz, i + 1, len(dateien))
        z = os.path.join(alt_ordner, rel)
        os.makedirs(os.path.dirname(z), exist_ok=True)
        kopiere_sicher(p, z)          # über eine Hilfsdatei: die alte Datei bleibt bis zum fertigen Kopieren erhalten
        if ins_register(z):
            with lock:
                luecken_index.setdefault((os.path.getsize(p), kopf_hash(p)), set()).add(os.path.dirname(z))
    lesefehler_setzen(alt_ordner, schlecht)
    zuordnung([("OK", os.path.join(alt_ordner, ablage_rel(v)), os.path.join(alt_ordner, m) if m else "",
                "neu gelesen, ersetzt Fassung mit %d kB unlesbaren Stellen (jetzt %d kB)" % (alt_unlesbar // 1024, schlecht // 1024))
               for v, m in paare])
    return True


def seite_b_ersetzen(alt_ordner, ziel_lokal, paare, schlecht, alt_unlesbar, sl, kurz):
    """Wie fassung_ersetzen, für eine neu gelesene Rückseite. Nur, wenn sie als eigene MP4 ("... - Seite B.mp4")
    neben der Vorderseite liegt; ist sie mit der Vorderseite in einer Datei zusammengefügt, False."""
    neu = sorted(glob.glob(os.path.join(glob.escape(ziel_lokal), "*.mp4")))
    paar = [(p, "%s - Seite B.mp4" % os.path.basename(p)[:-4]) for p in neu]
    alt = sorted(os.path.basename(p) for p in glob.glob(os.path.join(glob.escape(alt_ordner), "* - Seite B.mp4")))
    if not paar or sorted(z for _, z in paar) != alt:
        return False
    unterordner = os.path.join(ORIGINAL_ORDNER, "Seite B")
    dateien = paar + [(p, os.path.join(unterordner, os.path.relpath(rel, ORIGINAL_ORDNER))) for p, rel in originale(ziel_lokal)]
    for i, (p, rel) in enumerate(dateien):
        status[sl] = "%s: Ersetze die alte Rückseite im Ordner Output (%d von %d) ..." % (kurz, i + 1, len(dateien))
        z = os.path.join(alt_ordner, rel)
        os.makedirs(os.path.dirname(z), exist_ok=True)
        kopiere_sicher(p, z)
        if ins_register(z):
            with lock:
                luecken_index.setdefault((os.path.getsize(p), kopf_hash(p)), set()).add(os.path.dirname(z))
    lesefehler_setzen(os.path.join(alt_ordner, unterordner), schlecht)
    zuordnung([("OK", os.path.join(alt_ordner, unterordner, os.path.relpath(ablage_rel(v), ORIGINAL_ORDNER)),
                os.path.join(alt_ordner, m[:-4] + " - Seite B.mp4") if m else "",
                "Rückseite neu gelesen, ersetzt Fassung mit %d kB unlesbaren Stellen (jetzt %d kB)"
                % (alt_unlesbar // 1024, schlecht // 1024)) for v, m in paare])
    return True


def kapitel_von(mp4):
    r = sh(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", mp4])
    try:
        return [(float(c["start_time"]), c.get("tags", {}).get("title", "")) for c in json.loads(r.stdout)["chapters"]]
    except Exception:
        return []


def kopiere_sicher(src, dst, fs=lambda n: None):
    """Kopiert über eine Hilfsdatei ".kopie" mit bis zu 3 Versuchen und behält das Dateidatum."""
    for versuch in range(3):
        kopiert = [0]

        def f(n):
            kopiert[0] += n
            fs(n)
        try:
            kopiere(src, dst + ".kopie", f)
            if os.path.getsize(dst + ".kopie") != os.path.getsize(src):
                raise OSError("Dateigröße stimmt nicht")
            os.replace(dst + ".kopie", dst)
            try:
                st = os.stat(src)
                os.utime(dst, (st.st_atime, st.st_mtime))
            except OSError:
                pass
            return
        except OSError as e:
            fs(-kopiert[0])                  # Fortschritt dieses Versuchs zurücknehmen
            try:
                os.remove(dst + ".kopie")
            except OSError:
                pass
            if versuch == 2:
                raise RuntimeError("Kopieren fehlgeschlagen (%s): %s" % (os.path.basename(src), e))
            time.sleep(5)


def passt_zusammen(a, b):
    """Gleiche Bildgröße, Seitenverhältnis, Bildrate und Tonformat? Nur dann geht Anhängen ohne Neukodieren."""
    def eigenschaften(p):
        # pix_fmt, profile und level dazu: weicht der Kopf der Bildspur ab, wäre die zweite Hälfte nach -c copy kaputt
        r = sh(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,"
                "sample_aspect_ratio,r_frame_rate,sample_rate,channels,pix_fmt,profile,level", "-of", "json", p])
        try:
            return sorted(json.dumps(s, sort_keys=True) for s in json.loads(r.stdout)["streams"]
                          if s.get("codec_type") in ("video", "audio"))      # Kapitelspur nicht vergleichen
        except Exception:
            return None
    ea = eigenschaften(a)
    return ea is not None and ea == eigenschaften(b)


def rueckseite_anfuegen(partner, ordner_b, sl, kurz):
    """Fügt die Rückseite an die Vorderseite an: eine gemeinsame MP4 (Kapitel 'Seite A/B, Szene n'),
    die Originaldateien der Rückseite kommen in den Unterordner 'Seite B'.
    Gibt (Ordner, {MP4-Name der Rückseite: Pfad der MP4 im Ordner Output, in der sie jetzt steckt}) zurück."""
    ziel = partner["ordner"]
    a_mp4s, b_mp4s = partner["mp4s"], sorted(glob.glob(os.path.join(glob.escape(ordner_b), "*.mp4")))
    wohin = {}
    if len(a_mp4s) == 1 and len(b_mp4s) == 1:
        a, b = a_mp4s[0], b_mp4s[0]
        grund = "Vorder- und Rückseite haben unterschiedliches Bild- oder Tonformat"
        if passt_zusammen(a, b):
            status[sl] = "%s: Füge Vorder- und Rückseite zusammen ..." % kurz
            da, db = dauer(a), dauer(b)
            ka, kb = kapitel_von(a) or [(0.0, "")], kapitel_von(b) or [(0.0, "")]
            starts = [(s, "Seite A, %s" % (t or "Teil 1")) for s, t in ka] + [(da + s, "Seite B, %s" % (t or "Teil 1")) for s, t in kb]
            meta = os.path.join(ordner_b, ".kapitel.txt")
            zeilen = [";FFMETADATA1"]
            for i, (s, t) in enumerate(starts):
                e = starts[i + 1][0] if i + 1 < len(starts) else da + db
                t = re.sub(r"([=;#\\\n])", r"\\\1", t)       # Sonderzeichen der Kapiteldatei maskieren
                zeilen += ["[CHAPTER]", "TIMEBASE=1/1000", "START=%d" % round(s * 1000), "END=%d" % round(e * 1000), "title=" + t]
            with open(meta, "w", encoding="utf-8") as f:
                f.write("\n".join(zeilen) + "\n")
            liste = os.path.join(ordner_b, ".liste.txt")
            with open(liste, "w", encoding="utf-8") as f:
                f.write("".join("file '%s'\n" % p.replace("'", "'\\''") for p in (a, b)))
            ct = sh(["ffprobe", "-v", "error", "-show_entries", "format_tags=creation_time", "-of", "csv=p=0", a]).stdout.strip()
            neu = os.path.join(ordner_b, ".gesamt.mp4")
            r = sh(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", liste,
                    "-i", meta, "-map", "0:v:0", "-map", "0:a:0?", "-map_chapters", "1", "-c", "copy"] +
                   (["-metadata", "creation_time=" + ct] if ct else []) + ["-movflags", "+faststart", neu])
            if r.returncode == 0 and abs(dauer(neu) - da - db) < 2:
                status[sl] = "%s: Speichere die gemeinsame Datei ..." % kurz
                st = os.stat(a)
                os.utime(neu, (st.st_atime, st.st_mtime))     # Datum der Vorderseite behalten
                kopiere_sicher(neu, a)
                wohin[os.path.basename(b)] = a
            else:
                grund = r.stderr.strip()[-200:] or "Länge stimmt nicht"
        if not wohin:
            melde("Zusammenfügen nicht möglich (%s); die Rückseite wird als eigene Datei daneben gelegt." % grund)
            kopiere_sicher(b, a[:-4] + " - Seite B.mp4")
            wohin[os.path.basename(b)] = a[:-4] + " - Seite B.mp4"
    else:
        for p in b_mp4s:
            z = os.path.join(ziel, "%s - Seite B.mp4" % os.path.basename(p)[:-4])
            kopiere_sicher(p, z)
            wohin[os.path.basename(p)] = z
    status[sl] = "%s: Speichere die Originaldateien der Rückseite ..." % kurz
    for p, rel in originale(ordner_b):
        z = os.path.join(ziel, ORIGINAL_ORDNER, "Seite B", os.path.relpath(rel, ORIGINAL_ORDNER))
        os.makedirs(os.path.dirname(z), exist_ok=True)
        kopiere_sicher(p, z)
        if ins_register(z):
            with lock:
                luecken_index.setdefault((os.path.getsize(p), kopf_hash(p)), set()).add(os.path.dirname(z))
    return ziel, wohin


# ---------------------------------------------------------------- Daten-Discs: Fotos und Videos aller Formate
# Daten-CDs und -DVDs (alles ohne VIDEO_TS bzw. DVD_RTAV oben auf der Disc). Jede Foto- und Videodatei wird einmal
# gesichert, auch wenn sie auf der Disc doppelt liegt. Fotos werden JPG, Videos MP4; was umgewandelt werden musste,
# liegt zusätzlich unverändert im Unterordner "Originale".
FOTO_EXT = (r"\.(jpe?g|jpe|jfif|png|gif|bmp|tiff?|heic|heif|webp|mpo|jp2|psd|pcd|crw|cr2|cr3|nef|nrw|arw|srf|sr2|dng"
            r"|orf|rw2|raf|pef|srw|x3f|3fr|kdc|dcr|mrw)$")
VIDEO_ALLE = (r"\.(vob|vro|mts|m2ts|m2t|ts|mod|tod|mpg|mpeg|mpe|m1v|m2v|mp4|m4v|mov|qt|avi|mkv|webm|3gp|3g2|wmv|asf"
              r"|flv|f4v|ogv|dv|divx|rm|rmvb)$")
ORIGINALE = "Originale"
HASH_CACHE = os.path.join(ROOT, ".medien_hash.json")
medien_hash = {}                     # "Pfad|Größe|mtime" -> Hash der ersten 2 MB


def medienart(rel):
    """"foto", "video" oder None. VCD-Videos heißen .DAT und liegen in MPEGAV bzw. MPEG2."""
    b = os.path.basename(rel)
    if b.startswith(".") or re.search(r"(^|/)(VIDEO_TS\.VOB|VTS_\d\d_0\.VOB)$", rel, re.I):
        return None
    if re.search(FOTO_EXT, b, re.I):
        return "foto"
    if re.search(VIDEO_ALLE, b, re.I) or re.search(r"(^|/)(MPEGAV|MPEG2)/[^/]+\.dat$", rel, re.I):
        return "video"
    return None


def medien_liste(mp, ohne=()):
    """Alle Foto- und Videodateien der Disc (relativ), ohne versteckte Ordner und die Ordner in ohne."""
    erg = []
    for w, ds, fs in os.walk(mp):
        ds[:] = [x for x in ds if not x.startswith(".") and x != "__MACOSX" and
                 not (w == mp and x.upper() in ohne)]
        erg += [r for r in (os.path.relpath(os.path.join(w, f), mp) for f in fs) if medienart(r)]
    return sorted(erg)


BESCHAEDIGT = os.path.join(ROOT, "beschaedigte_dateien.json")   # {Datei im Ordner Output: unlesbare Bytes}


def beschaedigt_laden():
    """Einzelne Fotos und Videos, die nur mit Lücken gelesen werden konnten. Sie gelten beim Vergleich nicht als
    gesichert; liest das Programm sie später besser, ersetzt es sie."""
    try:
        with open(BESCHAEDIGT, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def beschaedigt_setzen(pfad, n):
    with lock:
        d = beschaedigt_laden()
        if n:
            d[pfad] = n
        elif d.pop(pfad, None) is None:
            return
        with open(BESCHAEDIGT + ".tmp", "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(BESCHAEDIGT + ".tmp", BESCHAEDIGT)


KURZ = 256 * 1024                # Bytes, die bei gleichem Namen und gleicher Größe verglichen werden


def treffer_suchen(p, bestand, lw=None, nur_name=False, kaputt=()):
    """(Pfad, sicher) einer gleichen Datei im Ordner Output oder (None, False). Sicher heißt gleiche Größe und gleiche
    ersten 2 MB (bei gleichem Namen: 256 kB). Lässt sich die Datei auf der Disc nicht zügig lesen (oder mit nur_name), genügen gleicher Name und
    auf das Byte gleiche Größe; dann ist sicher False."""
    size = os.path.getsize(p)
    kand = [k for k in bestand.get(size, ()) if k[0] not in kaputt]
    if not kand:
        return None, False

    def hash_von(np_, mt, n, zusatz):
        k = "%s|%d|%d%s" % (np_, size, mt, zusatz)
        if k not in medien_hash:
            for versuch in (1, 2):
                try:
                    medien_hash[k] = kopf_hash(np_, n)
                    break
                except OSError:
                    if not os.path.exists(np_):
                        raise IndexVeraltet(np_)
                    if versuch == 2:
                        return None
        return medien_hash[k]
    name = os.path.basename(p).casefold()
    gleichnamig = [k for k in kand if os.path.basename(k[0]).casefold() == name]
    h = None
    if not nur_name:
        try:
            # Gleicher Name und auf das Byte gleiche Größe: dann genügt der Anfang der Datei (mit Aufnahmezeit und
            # Vorschaubild). Das spart dem Laufwerk bis zu 7/8 des Lesens (1185 Fotos dauerten vorher 7 min)
            if gleichnamig:
                h = kopf_hash_disc(p, lw, KURZ)
                for np_, mt in gleichnamig:
                    if hash_von(np_, mt, KURZ, "|k") == h:
                        return np_, True
            h = kopf_hash_disc(p, lw)
        except OSError:
            h = None
    if h is None:
        for np_, _ in gleichnamig:
            if not os.path.exists(np_):
                if not os.path.exists(np_):
                    raise IndexVeraltet(np_)
            return np_, False
        return None, False
    for np_, mt in kand:
        if hash_von(np_, mt, 2 * 1024 * 1024, "") == h:
            return np_, True
    return None, False


class IndexVeraltet(Exception):
    """Im Ordner Output wurde seit dem Einlesen etwas umbenannt oder verschoben."""


def bestand_zu(groessen):
    """{Größe: [(Pfad, mtime)]} der schon gesicherten Dateien dieser Daten-Disc, aber nur, wenn sie früher mit Lücken
    gesichert wurde (Datei mit gleichem Namen und gleicher Größe in beschaedigte_dateien.json). Sonst leer."""
    namen, ordner, erg = {(os.path.basename(r), g) for r, g in groessen.items()}, set(), {}
    for p in beschaedigt_laden():
        if os.path.isfile(p) and (os.path.basename(p), os.path.getsize(p)) in namen:
            ordner.add(os.path.join(ZIEL_DIR, *os.path.relpath(p, ZIEL_DIR).split(os.sep)[:2]))
    for o in ordner:
        for w, _, ds in os.walk(o):
            for p in (os.path.join(w, d) for d in ds):
                if medienart(p):
                    st = os.stat(p)
                    erg.setdefault(st.st_size, []).append((p, int(st.st_mtime)))
    return erg


def passende_ordner(neu, schon, dateien):
    """{neue Datei: Zielordner}: Liegt mindestens die Hälfte der Dateien eines Disc-Ordners schon in einem
    fertigen Ordner, gehören die übrigen dazu und kommen in denselben. Heißen die Ordner auf
    beiden Seiten gleich (.../Fotos), gilt das auch für die Ordner daneben (.../Videos)."""
    anzahl, treffer = {}, {}
    for r in dateien:
        d = os.path.dirname(r)
        anzahl[d] = anzahl.get(d, 0) + 1
    for r, t in schon:
        if not t.startswith(ZIEL_DIR + os.sep):
            continue                                   # "doppelt auf der Disc"
        nd = os.path.dirname(t)
        if os.sep + ORIGINALE in nd:
            nd = nd.split(os.sep + ORIGINALE)[0]
        nd, d = mp4_ordner(nd) if os.sep + ORIGINAL_ORDNER in nd else nd, os.path.dirname(r)
        treffer.setdefault(d, {})
        treffer[d][nd] = treffer[d].get(nd, 0) + 1

    def erlaubt(nd):                                   # nie lose Dateien in "Fotos und Videos/2016" ablegen
        return len(os.path.relpath(nd, ZIEL_DIR).split(os.sep)) >= 2
    karte, oben = {}, {}
    for d, z in treffer.items():
        nd = max(z, key=z.get)
        if z[nd] < 2 or z[nd] * 2 < anzahl[d] or not erlaubt(nd):
            continue
        karte[d], n = nd, z[nd]
        while d and os.path.basename(d).casefold() == os.path.basename(nd).casefold():
            d, nd = os.path.dirname(d), os.path.dirname(nd)
            if not erlaubt(nd):
                break
            oben.setdefault(d, {})
            oben[d][nd] = oben[d].get(nd, 0) + n
    for d, z in oben.items():
        karte.setdefault(d, max(z, key=z.get))
    bekannt = [r for r, t in schon if t.startswith(ZIEL_DIR + os.sep)]

    def meist_bekannt(d):          # liegt mindestens die Hälfte von allem unter d schon im Ordner Output?
        unter = (lambda r: r.startswith(d + os.sep)) if d else (lambda r: True)
        return 2 * sum(map(unter, bekannt)) >= sum(map(unter, dateien))
    erg = {}
    for r in neu:
        d, rest = os.path.dirname(r), []
        while d not in karte and d:
            rest.insert(0, os.path.basename(d))
            d = os.path.dirname(d)
        # Ein Ordner ohne eigene Treffer kann ein anderes Ereignis sein: nur dazulegen, wenn die Disc sonst bekannt ist
        if d in karte and (d in treffer and not rest or meist_bekannt(d)):
            erg[r] = os.path.join(karte[d], *rest)
    return erg


def hash_cache(speichern=False):
    try:
        if speichern:
            with open(HASH_CACHE + ".tmp", "w", encoding="utf-8") as f:
                json.dump(dict(medien_hash), f)      # Kopie, falls ein zweites Laufwerk gerade vergleicht
            os.replace(HASH_CACHE + ".tmp", HASH_CACHE)
        elif not medien_hash:
            with open(HASH_CACHE, encoding="utf-8") as f:
                medien_hash.update(json.load(f))
    except (OSError, ValueError):
        pass


def foto_jpg(src, tmp):
    """Wandelt ein Foto in JPG um (sips, sonst ffmpeg). MPO: das erste Bild ist schon ein JPEG."""
    with open(src, "rb") as f:
        jpeg = f.read(3) == b"\xff\xd8\xff"
    if jpeg:
        shutil.copyfile(src, tmp)
    else:
        sh(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "92", src, "--out", tmp])
        if not os.path.exists(tmp) or os.path.getsize(tmp) == 0:
            sh(["ffmpeg", "-v", "error", "-y", "-i", src, "-frames:v", "1", "-q:v", "2", tmp])
    r = sh(["sips", "-g", "pixelWidth", tmp]) if os.path.exists(tmp) else None
    if not r or r.returncode or not re.search(r"pixelWidth: [1-9]", r.stdout):
        raise RuntimeError("Foto ließ sich nicht in JPG umwandeln")


def video_mp4(src, tmp, sl, text):
    """MP4, die auch das iPhone abspielt: taugliche MP4 bleiben, taugliche MOV/3GP werden umgepackt, alles andere neu kodiert.
    Gibt einen Hinweis zurück oder wirft einen Fehler."""
    import video_umwandeln as vu
    vu.anzeige = status
    info = vu.pruefen(src)
    if not info or not info["video"]:
        raise RuntimeError("kein lesbares Video (ffprobe)")
    e = os.path.splitext(src)[1][1:].lower()
    if vu.iphone_tauglich(e, info):
        if e in ("mp4", "m4v"):
            shutil.copyfile(src, tmp)
            return "unverändert"
        ton = ["-c:a", "copy"] if all(a["codec"] in ("aac", "mp3", "alac", "ac3", "eac3") for a in info["ton"]) \
            else vu.AAC
        tag = ["-tag:v", "hvc1"] if info["video"]["codec"] == "hevc" else []
        sh(["ffmpeg", "-v", "error", "-y", "-i", src, "-map", "0:V:0", "-map", "0:a:0?", "-c:v", "copy"] + tag + ton +
           ["-movflags", "+faststart", tmp])
        ist = dauer(tmp) if os.path.exists(tmp) else 0
        if ist > 0 and abs(ist - info["dauer"]) < max(2, info["dauer"] * 0.02):
            return "umgepackt"
    job = {"quellen": [src], "info": info, "mtime": os.path.getmtime(src)}
    _, h = vu.video_umwandeln(job, tmp, sl, text, kodierer() is HARDWARE)
    return h or "neu kodiert"


def daten_disc(lw, dev, sl, mp, dateien, auswerfen_danach=True, schaden=None):
    """Sichert alle Fotos und Videos einer Daten-Disc, die noch nicht im Ordner Output liegen. schaden: {Datei: unlesbare
    Bytes}, wenn die Dateien schon von der Disc gelesen sind (udf_auslesen)."""
    hash_cache()
    defekt, kaputt = dict(schaden or {}), beschaedigt_laden()
    fehler = ["%s: Eintrag im Dateisystem unlesbar" % r for r in defekt if r not in set(dateien)]
    fotos = sum(1 for r in dateien if medienart(r) == "foto")
    groessen = {r: os.path.getsize(os.path.join(mp, r)) for r in dateien}
    bestand = bestand_zu(groessen)
    haeufig = {}
    for g in groessen.values():
        haeufig[g] = haeufig.get(g, 0) + 1
    melde("Fotos und Videos erkannt: %d Fotos, %d Videos (%.1f GB)."
          % (fotos, len(dateien) - fotos, sum(groessen.values()) / 1e9), lw)
    neu, schon, unsicher, gesehen, zaeh = [], [], [], {}, 0.0
    for i, rel in enumerate(dateien):
        status[sl] = "Laufwerk %s: Prüfe Datei %d/%d ..." % (lw, i + 1, len(dateien))
        p, t0 = os.path.join(mp, rel), time.time()
        # Hat der Vergleich schon 2 min an schlechten Stellen gewartet, zählen für den Rest nur Name und Größe
        for versuch in (1, 2):
            try:
                t, sicher = treffer_suchen(p, bestand, lw, nur_name=rel in defekt or zaeh > 2 * 60, kaputt=kaputt)
                break
            except IndexVeraltet:     # höchstens einmal je Datei neu einlesen; danach stimmt der Bestand
                if versuch == 2:
                    raise RuntimeError("Im Ordner Output ändert sich gerade etwas, bitte die Disc noch einmal einlegen")
                bestand = bestand_zu(groessen)
        k = None
        if not t and rel not in defekt and haeufig[groessen[rel]] > 1 and zaeh <= 2 * 60:
            try:
                k = (groessen[rel], kopf_hash_disc(p, lw))
            except OSError:
                pass                  # als neu behandeln, das Lesen überspringt Fehler
        if time.time() - t0 > VERGLEICH_ZEIT:
            zaeh += time.time() - t0
        if disc_weg(dev, mp):
            raise RuntimeError("Die Disc wurde beim Vergleich entfernt oder das Laufwerk abgezogen, nichts gesichert")
        if t:
            schon.append((rel, t))
            if not sicher:
                unsicher.append((rel, t))
        elif k and k in gesehen:      # dieselbe Datei liegt auf der Disc zweimal
            schon.append((rel, "doppelt auf der Disc: " + gesehen[k]))
        else:
            if k:
                gesehen[k] = rel
            neu.append(rel)
    hash_cache(True)
    if unsicher:
        with open(os.path.join(ROOT, "wahrscheinlich_gesichert.txt"), "a", encoding="utf-8") as f:
            for r, t in unsicher:
                f.write("%s  %s  ->  %s\n" % (time.strftime("%Y-%m-%d %H:%M"), os.path.join(os.path.basename(mp), r), t))
        melde("%d Datei(en) ließen sich auf der Disc nicht zügig lesen. Im Ordner Output liegt jeweils eine Datei mit gleichem "
              "Namen und genau gleicher Größe, sie gelten deshalb als wahrscheinlich gesichert (Liste in "
              "wahrscheinlich_gesichert.txt)." % len(unsicher), lw)
    unsicher_namen = {r for r, _ in unsicher}
    zeilen_schon = [("schon gesichert", os.path.join(mp, r), t, "Daten-Disc, nicht erneut gesichert" +
                     (" (nur Name und Größe verglichen)" if r in unsicher_namen else "")) for r, t in schon]
    notiz("### Vergleich mit einer früheren Fassung\n" + "\n".join(
        ["schon gesichert%s  %s  ->  %s" % (" (nur Name und Größe)" if r in unsicher_namen else "", r, t) for r, t in schon] +
        ["neu  %s" % r for r in neu]))
    if not neu:
        c = code("Daten-Disc, nicht lesbar: " + "; ".join(fehler), lw) if fehler else ""
        melde("SCHON GESICHERT: Alle %d Fotos und Videos dieser Disc liegen schon im Ordner Output (z. B. \"%s\")%s. "
              "Nichts zu tun." % (len(dateien), os.path.dirname(schon[0][1]).replace(ZIEL_DIR + "/", ""),
                                  ", davon %d nur nach Name und Größe geprüft" % len(unsicher) if unsicher else "") +
              (" Achtung: %d weitere Datei(en) waren gar nicht lesbar." % len(fehler) if fehler else "") + c, lw)
        with open(os.path.join(ROOT, "schon_gesichert.txt"), "a", encoding="utf-8") as f:
            f.write("%s  Daten-Disc %s: %s\n" % (time.strftime("%Y-%m-%d %H:%M"), os.path.basename(mp), schon[0][1]))
        zuordnung(zeilen_schon)
        if auswerfen_danach:
            auswerfen(lw, dev)
            hinweis("Schon im Ordner Output, nächste Disc einlegen" + c)
        status.pop(sl, None)
        return
    # Wohin? Zu den schon gesicherten Dateien derselben Disc, sonst in einen neuen Ordner
    ziele = passende_ordner(neu, schon, dateien)
    for r in neu:                     # liegt die Datei schon beschädigt im Ordner Output, gehört die neue Fassung dorthin
        alt = next((k for k in kaputt if os.path.basename(k) == os.path.basename(r) and os.path.isfile(k)
                    and os.path.getsize(k) == groessen[r]), None)
        if alt:
            ziele[r] = os.path.dirname(alt)
    frei = [r for r in neu if r not in ziele]
    nf = sum(1 for r in neu if medienart(r) == "foto")
    melde("%d von %d Dateien werden jetzt gesichert (%d Fotos, %d Videos)%s."
          % (len(neu), len(dateien), nf, len(neu) - nf,
             ", %d davon in den Ordner, in dem die übrigen Dateien der Disc schon liegen" % len(ziele) if ziele else ""), lw)
    arbeit = os.path.join(ROOT, "Daten-Disc %s Laufwerk %s" % (time.strftime("%Y-%m-%d %H-%M-%S"), lw))
    disc, erg, th, fertig = os.path.join(arbeit, "disc"), {}, None, False
    stand, gelesen, t0 = Lesestand(lw), [0], time.time()
    gesamt = max(sum(groessen[r] for r in neu), 1)
    label = os.path.basename(mp)

    def fs(n):
        gelesen[0] += n
        status[sl] = "Laufwerk %s: Lese %d %%%s" % (lw, 100 * gelesen[0] / gesamt, ", %d unlesbare Stelle(n) übersprungen"
                                                    % stand.stellen if stand.stellen else "")

    def fragen():
        """Fragt nach dem Namen des neuen Ordners. Jahr für den Vorschlag: Aufnahmedatum (EXIF, laut sips) der schon
        gelesenen Fotos, sonst Dateidatum. Gelesen wird aus der lokalen Kopie, damit sips nie am Laufwerk hängt."""
        jahre, da = [], [q_ for q_ in (os.path.join(disc, r) for r in frei) if os.path.exists(q_)][:30]
        for q_ in da:
            m = re.search(r"creation: (\d{4})", sh(["sips", "-g", "creation", q_]).stdout) if medienart(q_) == "foto" else None
            if m and "1990" < m.group(1) <= time.strftime("%Y"):
                jahre.append(m.group(1))
        if not jahre:
            jahre = [time.strftime("%Y", time.localtime(os.path.getmtime(q_))) for q_ in da] or [time.strftime("%Y")]
        jahr = max(set(jahre), key=jahre.count)
        unbenannt = re.match(r"(untitled|unbenannt|cdrom|dvd|disc|disk|no name|neues volume|_udf_lw.*|\d+)( \d+)?$", label, re.I)
        vorschlag = jahr if unbenannt else "%s %s" % (jahr, label)
        erg.update(jahr=jahr, name=vorschlag)
        ff = sum(1 for r in frei if medienart(r) == "foto")
        erg["name"] = frage_name(vorschlag, "Disc mit %d neuen Fotos und %d neuen Videos, meist aus %s."
                                 % (ff, len(frei) - ff, jahr), None)[0]
    leser = None
    try:
        if auswerfen_danach:          # sonst muss die Disc danach eingehängt bleiben
            leser = direkt_start(lw, dev, mp, neu)
        gelesen_ok = []
        for rel in frei + [r for r in neu if r in ziele]:
            if stand.aufgegeben:
                fehler.append("%s: nicht gelesen, weil die Disc zu stark beschädigt ist" % rel)
                continue
            try:
                n = datei_lesen(os.path.join(mp, rel), os.path.join(disc, rel), {}, fs, stand)
            except OSError as e:
                n = -1
                fehler.append("%s: nicht lesbar (%s)" % (rel, e))
            if disc_weg(dev, mp):
                raise RuntimeError("Die Disc wurde beim Lesen entfernt oder das Laufwerk abgezogen, nichts gesichert; "
                                   "bitte noch einmal einlegen")
            n = max(n, defekt.get(rel, 0)) if n >= 0 else n
            if n >= groessen[rel] and groessen[rel]:
                n = -1                # nur Nullen: nicht als Foto oder Video ausgeben
                fehler.append("%s: vollständig unlesbar" % rel)
            if n < 0:
                if os.path.exists(os.path.join(disc, rel)):
                    os.remove(os.path.join(disc, rel))
                continue
            if n:
                defekt[rel] = n
            gelesen_ok.append(rel)
            if rel in frei and th is None and len(gelesen_ok) >= min(10, len(frei)):
                th = threading.Thread(target=fragen, daemon=True)
                th.start()
        if not gelesen_ok:
            raise RuntimeError("keine neue Datei der Disc ließ sich lesen: " + "; ".join(fehler)[:1500])
        if th is None and any(r in frei for r in gelesen_ok):
            th = threading.Thread(target=fragen, daemon=True)
            th.start()
        fertig = True
    finally:
        if leser:
            leser.zu()
        if not fertig:
            shutil.rmtree(arbeit, ignore_errors=True)
    if auswerfen_danach:
        melde("Disc gelesen in %s min. Sie wird ausgeworfen, die nächste kann hinein." % mmss(time.time() - t0), lw)
        auswerfen(lw, dev)
        hinweis("Disc gelesen, die nächste kann hinein")
        status[sl] = "Laufwerk %s: bereit für die nächste DVD" % lw
    # Umwandeln und Speichern im Hintergrund, damit die nächste Disc nicht warten muss
    t2 = threading.Thread(target=mit_notiz(daten_abschliessen), args=(lw, arbeit, label, gelesen_ok, ziele, defekt, fehler, erg, th,
                                                           zeilen_schon, stand), daemon=True)
    t2.start()
    with lock:
        nacharbeit.append(t2)


reserviert = set()                # Zielpfade, die gerade geschrieben werden


def freier_pfad(z, n):
    """Zielpfad im Ordner Output, der nichts überschreibt: bei belegtem Namen "Name (2).jpg". Liegt dort dieselbe Datei mit
    mehr Lücken als jetzt (n unlesbare Bytes), wird sie ersetzt; ist die neue nicht besser, None."""
    with lock:
        basis, e = os.path.splitext(z)
        i, kaputt = 2, beschaedigt_laden()
        while z in reserviert or os.path.exists(z):
            if z in kaputt and z not in reserviert:
                if n >= kaputt[z]:
                    return None
                break
            z, i = "%s (%d)%s" % (basis, i, e), i + 1
        reserviert.add(z)
        return z


def daten_abschliessen(lw, arbeit, label, neu, ziele, defekt, fehler, erg, th, zeilen_schon, stand):
    """Wandelt die gelesenen Dateien einer Daten-Disc um und legt sie in den Ordner Output."""
    sj, disc, belegt = "2job%d" % int(time.time() * 1000), os.path.join(arbeit, "disc"), []
    try:
        if th:
            status[sj] = "Warte auf den Namen der Disc ..."
            th.join()
        name = erg.get("name") or label
        ablage = []                   # (lokale Datei, Unterordner im Ziel, Dateiname, Disc-Pfad, Hinweis, unlesbare Bytes)
        for i, rel in enumerate(neu):
            src, art, stamm = os.path.join(disc, rel), medienart(rel), os.path.splitext(os.path.basename(rel))[0]
            tmp = os.path.join(arbeit, "fertig", str(i), stamm + (".jpg" if art == "foto" else ".mp4"))
            os.makedirs(os.path.dirname(tmp), exist_ok=True)
            text = "%s: %s %d/%d" % (name[:25], "Foto" if art == "foto" else "Video", i + 1, len(neu))
            status[sj] = text
            n = defekt.get(rel, 0)
            try:
                h = foto_jpg(src, tmp) if art == "foto" else video_mp4(src, tmp, sj, text)
                st = os.stat(src)
                os.utime(tmp, (st.st_atime, st.st_mtime))
                if h == "unverändert" or (art == "foto" and os.path.splitext(rel)[1].lower() in (".jpg", ".jpeg")
                                          and os.path.getsize(tmp) == st.st_size):
                    ablage.append((tmp, "", os.path.basename(rel) if art == "foto" else os.path.basename(tmp), rel,
                                   "unverändert", n))
                else:
                    ablage += [(tmp, "", os.path.basename(tmp), rel, h or "umgewandelt", n),
                               (src, ORIGINALE, os.path.basename(rel), rel, "Original", n)]
            except Exception as e:
                fehler.append("%s: %s" % (rel, str(e)[-200:]))
                ablage.append((src, ORIGINALE, os.path.basename(rel), rel, "nur Original, Umwandlung fehlgeschlagen", n))
        ziel_bereit(sj)
        neuer = None
        frei = [r for r in neu if r not in ziele]
        if frei:
            nf = sum(1 for r in frei if medienart(r) == "foto")
            with lock:
                neuer = ziel_ordner(name, erg.get("jahr") or "", " (Fotos)" if nf == len(frei) else " (Video)" if nf == 0
                                 else " (Fotos und Videos)")
                os.makedirs(neuer)
        gesamt, kopiert = max(sum(os.path.getsize(a[0]) for a in ablage), 1), [0]

        def fs2(n):
            kopiert[0] += n
            status[sj] = "%s: Speichere im Ordner Output %d %%" % (name[:30], 100 * kopiert[0] / gesamt)
        zeilen, ordner, original_von, luecken = [], {}, {}, []
        for lokal, unter, datei, rel, h, n in sorted(ablage, key=lambda a: a[4] != "Original"):   # Originale zuerst
            if rel in ziele:
                z = os.path.join(ziele[rel], unter, datei)
            else:                     # neuer Ordner: Unterordner der Disc bleiben, Originale gesammelt in "Originale"
                z = os.path.join(neuer, unter, os.path.dirname(rel), datei)
            z = freier_pfad(z, n)
            if z is None:
                melde("%s ist auch diesmal nicht besser lesbar, die Fassung im Ordner Output bleibt." % rel, lw)
                continue
            belegt.append(z)
            os.makedirs(os.path.dirname(z), exist_ok=True)
            kopiere_sicher(lokal, z, fs2)
            beschaedigt_setzen(z, n)
            if n and h != "Original":
                luecken.append("%s (%d kB)" % (rel, n // 1024 or 1))
            if h == "Original":
                original_von[rel] = z
                continue
            nur = h.startswith("nur")
            o = os.path.dirname(z) if not nur else os.path.dirname(os.path.dirname(z))
            ordner[o] = ordner.get(o, 0) + 1
            zeilen.append(("Fehler" if nur else "OK", original_von.get(rel, z), "" if nur else z, "Daten-Disc, " + h +
                           (", %d Bytes unlesbar" % n if n else "")))
        notiz("### Gespeichert\n" + "\n".join("%s  %s  ->  %s  (%s)" % (a, o, z or "-", h) for a, o, z, h in zeilen))
        zuordnung(zeilen + zeilen_schon)
        shutil.rmtree(arbeit, ignore_errors=True)
        c = ""
        if luecken or fehler:
            c = code("Daten-Disc %s: %d Datei(en) mit Lücken: %s\n%d Datei(en) nicht gesichert oder nicht umgewandelt: %s\n"
                     "%d s Wartezeit an Fehlern" % (label, len(luecken), "; ".join(luecken), len(fehler), "; ".join(fehler),
                                                   stand.fehlzeit), lw)
            melde("Achtung: %s%s Tipp: Disc reinigen und noch einmal einlegen%s." % (
                "%d Datei(en) haben Lücken: %s. " % (len(luecken), "; ".join(luecken)[:300]) if luecken else "",
                "%d Datei(en) fehlen oder ließen sich nicht umwandeln: %s." % (len(fehler), "; ".join(fehler)[:300])
                if fehler else "",
                "; dann werden nur diese Dateien nachgeholt" if luecken else "; sie wird dann noch einmal ganz gesichert"), lw)
        wo = ", ".join("\"%s\" (%d)" % (o.replace(ZIEL_DIR + "/", ""), k) for o, k in sorted(ordner.items(), key=lambda x: -x[1])[:5])
        melde("FERTIG: %d neue Dateien der Disc \"%s\" liegen jetzt im Ordner Output in %s." % (len(zeilen), label, wo or "-") + c)
        hinweis("Fertig: %s" % (name if neuer else label) + c)
    except Exception as e:
        c = code("Ausnahme bei Daten-Disc %s: %s" % (label, e))
        melde("PROBLEM bei der Disc \"%s\": %s. Die gelesenen Dateien bleiben in \"%s\"." % (label, e, arbeit) + c)
        hinweis("Problem bei: " + label + "." + c)
    finally:
        with lock:
            reserviert.difference_update(belegt)
        status.pop(sj, None)


TON_EXT = {".aiff", ".aif", ".aifc", ".wav", ".mp3", ".m4a", ".m4b", ".m4p", ".aac", ".flac", ".wma", ".ogg", ".cda", ".m3u",
           ".pls"}


def andere_dateien_melden(lw, dev, mps):
    """Disc mit Dateisystem und Dateien, aber ohne Fotos und Videos (z. B. Dokumente, Musik). True, wenn gemeldet."""
    endungen = {}
    for w, ds, fs in (x for mp in mps for x in os.walk(mp)):
        ds[:] = [x for x in ds if not x.startswith(".")]
        for f in fs:
            if not f.startswith("."):
                e = os.path.splitext(f)[1].lower() or "(ohne)"
                endungen[e] = endungen.get(e, 0) + 1
    if not endungen:
        return False
    liste = ", ".join("%s %d" % kv for kv in sorted(endungen.items(), key=lambda kv: -kv[1])[:12])
    if set(endungen) <= TON_EXT:           # Musik wird nicht gesichert, also auch kein Fehlercode
        melde("Musik-CD (%s). Darauf sind keine Fotos und Videos, die Disc wird ausgeworfen." % liste, lw)
        hinweis("Musik-CD, nächste Disc einlegen")
        auswerfen(lw, dev)
        return True
    c = code("Daten-Disc ohne Fotos und Videos, Endungen: %s" % liste, lw)
    melde("Auf dieser Disc sind Dateien, aber keine Fotos und Videos (Endungen: %s). Nichts zu sichern, die Disc "
          "wird ausgeworfen.%s" % (liste, c), lw)
    hinweis("Keine Fotos oder Videos auf der Disc." + c)
    auswerfen(lw, dev)
    return True


def laufwerk_schleife(lw):
    zuletzt = None
    while True:
        dev = None
        try:
            typ, dev = disc_status(lw)
            if dev is None or dev == zuletzt:
                zuletzt = dev
                if dev is None and "1lw%s" % lw in status and "bereit" not in status["1lw%s" % lw]:
                    status.pop("1lw%s" % lw, None)
                time.sleep(1.5)
                continue
            zuletzt = dev
            disc_bearbeiten(lw, typ, dev)
        except LaufwerkHaengt:
            time.sleep(5)
        except Exception as e:
            melde("Fehler: %s. Die Disc wird ausgeworfen." % e + code("Ausnahme: %s" % e, lw), lw)
            try:
                auswerfen(lw, dev)
            except Exception:
                pass
            status.pop("1lw%s" % lw, None)
            time.sleep(3)


def main():
    os.makedirs(ZIEL_DIR, exist_ok=True)
    os.makedirs(ROOT, exist_ok=True)
    sys.stdout.write("\x1b]0;DVD-Digitalisierung\x07")
    print("DVD-Digitalisierung\n===================\nDVD einlegen oder USB-Stick anstecken, Namen eingeben, fertig. "
          "Das Fenster offen lassen.\nDie Eingabetaste öffnet die Auswahl des Laufwerks.\n"
          "Ergebnis: MP4 und Originaldateien im Ordner Output neben dem Programm.\n")
    global sperre
    sperre = open(os.path.join(ROOT, ".dvd_digitalisieren.lock"), "w")
    try:          # ein zweites Fenster würde beim Start die laufende Arbeit des ersten löschen
        fcntl.flock(sperre, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Das Programm läuft schon in einem anderen Fenster. Dieses Fenster kann geschlossen werden.")
        sys.exit(0)
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("ffmpeg fehlt. Bitte das Programm über \"DVD digitalisieren.command\" starten, das installiert es.")
        sys.exit(1)
    subprocess.Popen(["caffeinate", "-i", "-m", "-s", "-w", str(os.getpid())])
    for alt in glob.glob(os.path.join(ROOT, "_in_arbeit_*")):
        shutil.rmtree(alt, ignore_errors=True)
    rest = [os.path.dirname(f) for f in glob.glob(os.path.join(glob.escape(ROOT), "*", AUFTRAG))]
    if rest:
        nacharbeit.append(threading.Thread(target=liegengebliebenes, args=(rest,), daemon=True))
        nacharbeit[-1].start()
    threading.Thread(target=anzeige_schleife, daemon=True).start()
    threading.Thread(target=laufwerk_waechter, daemon=True).start()
    threading.Thread(target=index_bauen, daemon=True).start()
    import usb_einlesen as usb       # Auswahl der Quelle, USB-Sticks und Ordner
    usb.einrichten(sys.modules[__name__])
    alte_aufnahmen.einrichten(sys.modules[__name__])
    usb.start()
    gestartet, gewarnt = set(), False
    while True:
        lw = laufwerke() if usb.dvd_an.is_set() else []     # erst lesen, wenn das DVD-Laufwerk gewählt ist
        if usb.dvd_an.is_set() and not lw and not gestartet and not gewarnt:
            melde("Kein DVD-Laufwerk gefunden. Bitte ein DVD-Laufwerk oder einen USB-Stick anschließen.")
            gewarnt = True
        for d in lw:
            if d not in gestartet:
                gestartet.add(d)
                melde("Laufwerk %s ist bereit. Bitte eine DVD einlegen." % d)
                threading.Thread(target=laufwerk_schleife, args=(d,), daemon=True).start()
        with lock:
            nacharbeit[:] = [t for t in nacharbeit if t.is_alive()]
        time.sleep(3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        offen = [t for t in nacharbeit if t.is_alive()]
        if offen:
            print("\nEs werden noch %d DVD(s) fertig umgewandelt und gespeichert. Bitte warten "
                  "(nochmal Ctrl+C bricht ab)." % len(offen))
            try:
                for t in offen:
                    t.join()
                print("Alles gespeichert.")
            except KeyboardInterrupt:
                print("\nAbgebrochen. Nicht fertige DVDs liegen im Ordner Protokolle.")
        else:
            print()

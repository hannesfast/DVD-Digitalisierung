# -*- coding: utf-8 -*-
"""Liest Videos von USB-Sticks, Speicherkarten, USB-Platten und aus Ordnern ein (Aufruf aus dvd_digitalisieren.py).

Ein Stick kann mehrere Aufnahmen enthalten, z. B. fünf digitalisierte Videokassetten. aufnahmen_suchen() trennt sie nach
der Ordnerstruktur:
 - Jeder Ordner mit VIDEO_TS oder DVD_RTAV ist eine Aufnahme, ebenso jeder Ordner, in dem VTS_01_1.VOB usw. direkt
   liegen. Gleiche Dateinamen in verschiedenen Ordnern sind deshalb kein Problem.
 - Andere Videodateien (z. B. Kassette1.vob, Film.mpg) bilden je Ordner eine Aufnahme mit einer MP4 je Datei. Ganz oben
   auf dem Stick ist jede Datei eine eigene Aufnahme, weil es dort keinen gemeinsamen Ordnernamen gibt.
Der Stick wird nur gelesen. Kopieren, Umwandeln und Ablegen laufen gleichzeitig, jeweils eine Aufnahme nach der anderen
(siehe verarbeiten()): Mehrere Lesevorgänge zugleich bremsen einen Stick, und der Hardware-Kodierer des Macs ist mit
einem Video ausgelastet (Messung 2026-12-24 auf dem M4: 18,8-fache Echtzeit mit einem, 18,9-fache mit zwei Videos).
USB-Version und Dateisystem regelt macOS; das Programm liest über das Dateisystem und nimmt, was der Anschluss hergibt.

Diese Datei ist in beiden Fassungen des Programms gleich. p ist das Hauptprogramm, siehe einrichten().
"""
import os, plistlib, queue, re, shutil, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

p = None                         # Modul dvd_digitalisieren, gesetzt von einrichten()
menue = threading.Event()        # gesetzt: die Auswahl soll erscheinen
dvd_an = threading.Event()       # gesetzt: DVD-Laufwerke werden automatisch gelesen
laeuft = [None]                  # Pfad des Sticks oder Ordners, der gerade eingelesen wird
VTS = r"VTS_(\d\d)_[1-9]\.VOB$"
DVD_DATEI = r"(VIDEO_TS|VTS_\d\d_\d)\.(VOB|IFO|BUP)$"
# Solange ein DVD-Laufwerk liest, antworten drutil und diskutil erst nach bis zu einer Minute (beobachtet am 2026-12-24)
SUCHE = "Suche Laufwerke (kann mit eingelegter Disc eine Minute dauern) ..."
SYSTEM_ORDNER = {"__macosx", "$recycle.bin", "system volume information", "audio_ts"}


def einrichten(programm):
    global p
    p = programm


# ---------------------------------------------------------------- Laufwerke finden
def volumes():
    """Eingehängte USB-Sticks, Speicherkarten, externe Platten und Disk-Images (auch ISO): [(Name, Pfad)]. DVDs,
    Netzlaufwerke und die eingebaute Platte gehören nicht dazu."""
    erg = []
    for z in subprocess.run(["/sbin/mount"], capture_output=True, text=True).stdout.splitlines():
        m = re.match(r"(/dev/disk\S+) on (/Volumes/.+) \(([^,()]+)[^()]*\)$", z)
        if not m or "nobrowse" in z.rsplit("(", 1)[1]:
            continue
        try:
            r = subprocess.run(["diskutil", "info", "-plist", m.group(1)], capture_output=True, timeout=20)
            d = plistlib.loads(r.stdout)
        except Exception:
            continue
        if m.group(3) in ("udf", "cd9660", "cddafs") and d.get("BusProtocol") != "Disk Image":
            continue                             # eine echte DVD oder CD
        if any(k.startswith("Optical") for k in d) or (d.get("Internal") and not d.get("RemovableMediaOrExternalDevice")
                                                       and not d.get("RemovableMedia")):
            continue
        erg.append((os.path.basename(m.group(2)), m.group(2)))
    return erg


def liste_waehlen(text, eintraege, mehrere=False, knopf="Weiter", vorwahl=None):
    """Auswahlfenster. Gibt die Nummern der gewählten Einträge zurück, bei Abbruch None. vorwahl: Nummern der Einträge,
    die schon markiert sind; ohne Angabe alle (mehrere) oder der erste."""
    if vorwahl is None:
        vorwahl = range(len(eintraege)) if mehrere else [0]
    zeilen = ["%d.  %s" % (i + 1, p.q(e)) for i, e in enumerate(eintraege)]
    lst = "{" + ", ".join('"%s"' % z for z in zeilen) + "}"
    r = p.dialog('set l to %s\nset a to choose from list l with title "DVD-Digitalisierung" with prompt "%s" '
                 'default items %s OK button name "%s" cancel button name "Abbrechen"%s\n'
                 'if a is false then return ""\nset AppleScript\'s text item delimiters to linefeed\nreturn a as text'
                 % (lst, p.q(text), "{" + ", ".join("item %d of l" % (i + 1) for i in vorwahl) + "}", knopf,
                    " with multiple selections allowed" if mehrere else ""))
    return [int(z.split(".")[0]) - 1 for z in r.splitlines()] if r else None


def quelle_waehlen():
    """Fragt, woher eingelesen wird: ("dvd", ""), ("ordner", Pfad) oder None bei Abbruch."""
    wahl, texte = [], []
    p.status["0suche"] = SUCHE
    lw = p.laufwerke()
    if lw:
        wahl.append(("dvd", ""))
        texte.append("DVD-Laufwerk" if len(lw) == 1 else "DVD-Laufwerke (%d)" % len(lw))
    for name, pfad in volumes():
        try:
            gb = " (%.0f GB)" % (shutil.disk_usage(pfad).total / 1e9)
        except OSError:
            gb = ""
        wahl.append(("ordner", pfad))
        texte.append("USB / externes Laufwerk: %s%s" % (name, gb))
    wahl.append(("wählen", ""))
    texte.append("Anderer Ordner ...")
    p.status.pop("0suche", None)
    r = liste_waehlen("Woher sollen die Videos eingelesen werden?", texte)
    if not r:
        return None
    art, pfad = wahl[r[0]]
    if art == "wählen":
        pfad = p.dialog('return POSIX path of (choose folder with prompt "Ordner mit den Videos wählen")')
        return ("ordner", pfad.rstrip("/") or "/") if pfad else None
    return art, pfad


# ---------------------------------------------------------------- Aufnahmen finden
def aufnahmen_suchen(wurzel):
    """(Aufnahmen, {Endung: Zahl} der übrigen Dateien, unlesbare Ordner). Eine Aufnahme ist ein Dictionary:
    art ("DVD-Video", "DVD-VR", "Videos"), ordner (relativ), name (Vorschlag), dateien und videos (beide relativ)."""
    erg, andere, gesperrt = [], {}, []

    def neu(art, ordner, dateien, videos, name=None):
        erg.append({"art": art, "ordner": ordner, "dateien": dateien, "videos": videos, "name": name,
                    "bytes": sum(os.path.getsize(os.path.join(wurzel, d)) for d in dateien)})
    for w, ds, fs in os.walk(wurzel, onerror=lambda e: gesperrt.append(str(e.filename))):
        ds[:] = sorted(d for d in ds if not d.startswith(".") and d.lower() not in SYSTEM_ORDNER)
        ordner = os.path.relpath(w, wurzel)
        ordner = "" if ordner == "." else ordner
        fs = sorted(f for f in fs if not f.startswith("."))
        rel = lambda namen: [os.path.join(ordner, f) for f in namen]
        weg = set()
        vts = [f for f in fs if re.match(VTS, f, re.I)]
        if vts:
            weg = {f for f in fs if re.match(DVD_DATEI, f, re.I)}
            neu("DVD-Video", ordner, rel(sorted(weg)), rel(vts))
        vro = [f for f in fs if f.lower().endswith(".vro")] if os.path.basename(w).upper() == "DVD_RTAV" else []
        if vro:
            weg = set(fs)
            neu("DVD-VR", ordner, rel(fs), rel(vro))
        lose = [f for f in fs if f not in weg and p.medienart(os.path.join(ordner, f)) == "video"]
        if lose and ordner:
            neu("Videos", ordner, rel(lose), rel(lose))
        for f in lose if not ordner else []:
            neu("Videos", "", [f], [f], os.path.splitext(f)[0])
        for f in fs:
            if f not in weg and f not in lose and not re.match(DVD_DATEI, f, re.I):
                e = os.path.splitext(f)[1].lower() or "(ohne)"
                andere[e] = andere.get(e, 0) + 1
    # Namensvorschlag: Ordnerpfad ohne VIDEO_TS und ohne das, was alle Aufnahmen gemeinsam haben
    pfade = [[t for t in a["ordner"].split(os.sep) if t and t.upper() not in ("VIDEO_TS", "DVD_RTAV")] for a in erg]
    tief, gemeinsam = [t for t in pfade if t], 0       # Dateien ganz oben haben keinen Ordner und zählen nicht mit
    while len(tief) > 1 and all(len(t) > gemeinsam + 1 for t in tief) and len({t[gemeinsam] for t in tief}) == 1:
        gemeinsam += 1
    for a, t in zip(erg, pfade):
        a["name"] = a["name"] or " - ".join(t[gemeinsam:]) or os.path.basename(wurzel) or "Video"
    return erg, andere, gesperrt


def art_text(a):
    """"DVD-Dateien (VOB)", "MP4" usw. für die Auswahl; auf Sticks vom Digitalisierungsdienst liegt oft beides."""
    if a["art"] == "DVD-Video":
        return "DVD-Dateien (VOB)"
    if a["art"] == "DVD-VR":
        return "DVD-Dateien (VRO)"
    return " und ".join(sorted({os.path.splitext(v)[1][1:].upper() for v in a["videos"]}))


def dvd_titel(wurzel, a):
    """Länge jedes Titels einer DVD-Video laut IFO in s. Leer, wenn eine IFO fehlt oder VOB-Dateien unvollständig sind."""
    laengen = []
    for nr in sorted({re.search(VTS, v, re.I).group(1) for v in a["videos"]}):
        ifo = [d for d in a["dateien"] if re.search(r"VTS_%s_0\.IFO$" % nr, d, re.I)]
        try:
            ifo = os.path.join(wurzel, ifo[0])
            laengen.append(p.ifo_lesen(ifo)[2])
            with open(ifo, "rb") as f:
                d = f.read()
            z32 = lambda i: int.from_bytes(d[i:i + 4], "big")
            pgc = z32(0xCC) * 2048 + z32(z32(0xCC) * 2048 + 12)
            zellen = pgc + int.from_bytes(d[pgc + 0xE8:pgc + 0xEA], "big")
            ende = max(z32(zellen + 24 * c + 20) for c in range(d[pgc + 3])) + 1        # letzter Sektor aller Zellen
        except Exception:
            return []
        if sum(os.path.getsize(os.path.join(wurzel, v)) for v in a["videos"]
               if re.search(VTS, v, re.I).group(1) == nr) < ende * 2048:
            return []
    return laengen


def doppelte_markieren(wurzel, alle):
    """Setzt a["doppelt"] bei einzelnen Videos (MP4), die dieselbe Aufnahme sind wie die DVD-Dateien im selben Ordner:
    gleicher Ordner und gleiche Länge. Sie sind in der Auswahl nicht markiert, sonst läge alles doppelt am Ziel."""
    dvds = {}
    for a in alle:
        if a["art"] == "DVD-Video":
            o = a["ordner"]
            dvds[os.path.dirname(o) if os.path.basename(o).upper() == "VIDEO_TS" else o] = a
    for a in alle:
        if a["art"] != "Videos" or a["ordner"] not in dvds:
            continue
        titel = dvd_titel(wurzel, dvds[a["ordner"]])
        laengen = [p.dauer(os.path.join(wurzel, v)) for v in a["videos"]]
        gleich = lambda x, y: x > 0 and abs(x - y) <= max(3.0, y * 0.005)
        a["doppelt"] = bool(titel) and (gleich(sum(laengen), sum(titel)) or all(any(gleich(x, t) for t in titel) for x in laengen))


def schon_gesichert(wurzel, a):
    """Ordner auf dem NAS, wenn dort alle Videos der Aufnahme schon liegen, sonst None. Die Fassung ohne NAS vergleicht
    nicht, dort ist das Ergebnis immer None."""
    if not hasattr(p, "nas_vergleich"):
        return None
    if a["art"] != "Videos":
        ziel, gleich, _ = p.nas_vergleich(wurzel, a["videos"])
        return ziel if gleich else None
    p.nas_vergleich(wurzel, [])               # wartet auf den Bestand und liest ihn ein, falls das NAS erst jetzt da ist
    p.hash_cache()
    ziel = None
    for v in a["videos"]:
        for versuch in (1, 2):
            try:
                t, sicher = p.nas_treffer(os.path.join(wurzel, v))
                break
            except p.IndexVeraltet:
                if versuch == 2:
                    return None
                p.nas_neu_einlesen()
        if not (t and sicher):
            return None
        ziel = p.mp4_ordner(os.path.dirname(t))
    p.hash_cache(True)
    return ziel


def name_fragen(a, nr, anzahl):
    """Fragt nach dem Namen einer Aufnahme. Ohne Antwort innerhalb von 30 min gilt der Vorschlag."""
    dateien = ", ".join(os.path.basename(v) for v in a["videos"][:6]) + (" ..." if len(a["videos"]) > 6 else "")
    text = ("Aufnahme %d von %d: %s\n%s (%.1f GB)\n\nWie soll sie heißen? Bitte das Jahr der Aufnahme voranstellen, z. B. "
            "1994 Weihnachten. Das Datum der Dateien ist oft nur der Tag der Digitalisierung und wird deshalb nicht "
            "verwendet. Ohne Jahr kommt sie in den Ordner Ohne Jahr."
            % (nr, anzahl, a["ordner"] or "ohne Ordner", dateien, a["bytes"] / 1e9))
    r = p.dialog('set a to (display dialog "%s" default answer "%s" with title "DVD-Digitalisierung" buttons {"OK"} '
                 'default button "OK" giving up after 1800)\nif gave up of a then return ""\nreturn text returned of a'
                 % (p.q(text), p.q(a["name"])))
    sauber = lambda s: re.sub(r'[/:\\\x00-\x1f*?"<>|\[\]]', "-", s.strip()).strip(" .")
    return sauber(r or "") or sauber(a["name"]) or "Video"


# ---------------------------------------------------------------- Einlesen
def einlesen(wurzel):
    """Der ganze Ablauf für einen Stick oder Ordner."""
    label = os.path.basename(wurzel) or wurzel
    try:
        os.makedirs(p.INHALTE, exist_ok=True)
        p.faden.inhalt = os.path.join(p.INHALTE, "%s USB %s.txt" % (time.strftime("%Y-%m-%d %H-%M-%S"), label))
        _einlesen(wurzel, label)
    except Exception as e:
        c = p.code("Ausnahme bei %s: %s" % (wurzel, e))
        p.melde("PROBLEM beim Einlesen von \"%s\": %s." % (label, e) + c)
        p.hinweis("Problem bei: " + label + "." + c)
    finally:
        p.faden.inhalt = None
        p.status.pop("1usb", None)


def _einlesen(wurzel, label):
    p.status["1usb"] = "%s: Suche Videos ..." % label
    alle, andere, gesperrt = aufnahmen_suchen(wurzel)
    p.notiz("### Aufnahmen in %s\n" % wurzel + "\n".join(
        "%s  [%s]  %s\n    %s" % (a["name"], a["art"], a["ordner"] or "(oben)", "\n    ".join(a["dateien"])) for a in alle))
    if gesperrt:
        p.melde("Achtung: %d Ordner ließen sich nicht lesen (%s). Falls macOS den Zugriff verweigert: Systemeinstellungen, "
                "Datenschutz & Sicherheit, Dateien und Ordner, dort Terminal erlauben." % (len(gesperrt), ", ".join(gesperrt[:3])))
    if andere:
        p.melde("Diese Dateien auf \"%s\" sind keine Videos und werden NICHT gesichert: %s." % (
            label, ", ".join("%s %d" % kv for kv in sorted(andere.items(), key=lambda kv: -kv[1])[:10])))
    if ".iso" in andere:
        p.melde("Tipp zu den ISO-Dateien: im Finder doppelklicken, dann erscheinen sie als eigenes Laufwerk in der Auswahl.")
    if not alle:
        p.melde("Auf \"%s\" sind keine Videos." % label)
        return
    neu = []
    for i, a in enumerate(alle):
        p.status["1usb"] = "%s: Prüfe Aufnahme %d/%d ..." % (label, i + 1, len(alle))
        da = schon_gesichert(wurzel, a)
        if da:
            p.melde("SCHON GESICHERT: \"%s\" liegt unverändert in \"%s\"." % (a["name"], kurz(da)))
        else:
            neu.append(a)
    if not neu:
        p.melde("Alle %d Aufnahmen auf \"%s\" sind schon gesichert. Nichts zu tun." % (len(alle), label))
        return
    doppelte_markieren(wurzel, alle)
    p.melde("%d Aufnahme(n) auf \"%s\" gefunden: %s" % (
        len(neu), label, ", ".join("%s (%s)" % (a["name"], art_text(a)) for a in neu)[:500]))
    doppelt = [a for a in neu if a.get("doppelt")]
    if doppelt:
        p.melde("%d davon sind dieselbe Aufnahme wie die DVD-Dateien im selben Ordner und deshalb in der Auswahl nicht "
                "markiert: %s" % (len(doppelt), ", ".join("%s (%s)" % (a["name"], art_text(a)) for a in doppelt)[:300]))
    p.status["1usb"] = "%s: Warte auf die Auswahl ..." % label
    if len(neu) > 1 or doppelt:
        r = liste_waehlen("Welche Aufnahmen sollen eingelesen werden? Mit gedrückter Befehlstaste lassen sich einzelne ab- "
                          "oder dazuwählen." + (" Doppelte Aufnahmen sind nicht markiert." if doppelt else ""),
                          ["%s: %s, %d Datei%s, %.1f GB%s" % (
                              a["name"], art_text(a), len(a["videos"]), "en" if len(a["videos"]) > 1 else "", a["bytes"] / 1e9,
                              " (doppelt)" if a.get("doppelt") else "") for a in neu],
                          True, "Einlesen", [i for i, a in enumerate(neu) if not a.get("doppelt")])
        if not r:
            p.melde("Abgebrochen, es wurde nichts eingelesen.")
            return
        neu = [neu[i] for i in r]
    for i, a in enumerate(neu):           # alle Namen vorab, danach läuft alles ohne weitere Fragen
        a["name"] = name_fragen(a, i + 1, len(neu))
    verarbeiten(wurzel, label, neu)
    gut = sum(1 for a in neu if a.get("ok"))
    kurz_ = ["\"%s\"" % a["name"] for a in neu if a.get("ok") and a.get("warnung")]
    zusatz = " ACHTUNG, wahrscheinlich unvollständig: %s." % ", ".join(kurz_) if kurz_ else ""
    p.melde("\"%s\": %d von %d Aufnahmen sind fertig.%s" % (label, gut, len(neu), zusatz))
    p.hinweis("%s: %d von %d Aufnahmen fertig.%s" % (label, gut, len(neu), zusatz))


def kurz(pfad):
    return pfad.replace(basis() + "/", "")


def basis():
    return getattr(p, "NAS_DIR", None) or p.ZIEL_DIR


def verarbeiten(wurzel, label, neu):
    """Kopiert, wandelt um und legt ab, alles gleichzeitig. So ist der Stick so früh wie möglich wieder frei, und
    insgesamt zählt nur der langsamste der drei Schritte. a["ok"] sagt danach, ob eine Aufnahme fertig ist."""
    bereit = queue.Queue()

    def kopierer():
        t0, n = time.time(), 0
        for i, a in enumerate(neu):
            a["text"] = "%s (%d/%d)" % (a["name"][:30], i + 1, len(neu))
            kopiert = False
            while wieder_da(wurzel, label) and not kopiert:
                kopiert = schritt(kopieren, wurzel, a, neu)
                if not kopiert and os.path.isdir(wurzel):
                    break                         # Fehler dieser Aufnahme, schon gemeldet; weiter mit der nächsten
            if kopiert:
                n += a["bytes"]
                bereit.put(a)
            elif not os.path.isdir(wurzel):
                p.melde("\"%s\" fehlt weiter. Nicht eingelesen: %s." % (label, ", ".join(x["name"] for x in neu[i:])))
                break
        bereit.put(None)
        p.status.pop("1usb", None)
        if n and wurzel.startswith("/Volumes/") and os.path.isdir(wurzel):
            mbs = n / 1e6 / max(time.time() - t0, 0.01)
            p.melde("\"%s\" ist kopiert (%.1f GB, %.0f MB/s) und kann ausgeworfen werden. Umgewandelt wird auf dem Mac."
                    % (label, n / 1e9, mbs))
            if mbs < 45 and n > 5e8 and not a.get("gewartet"):     # USB 2 schafft in der Praxis höchstens ca. 40 MB/s
                p.melde("Das ist USB-2-Tempo. Kann der Stick USB 3, hilft beim nächsten Mal ein anderer Anschluss oder Adapter.")
            p.hinweis(label + " ist kopiert und kann ausgeworfen werden")
    threading.Thread(target=p.mit_notiz(kopierer), daemon=True).start()
    with ThreadPoolExecutor(1) as ablage:
        for a in iter(bereit.get, None):
            if schritt(umwandeln, a):
                ablage.submit(p.mit_notiz(schritt), ablegen, label, a)
    p.status.pop("2usb", None)


def wieder_da(wurzel, label):
    """Wurde das Laufwerk abgezogen, wartet das Programm bis zu 10 min darauf und macht dann weiter. True, wenn es da ist."""
    if not os.path.isdir(wurzel):
        p.melde("\"%s\" wurde abgezogen. Bitte wieder anstecken, dann geht es von selbst weiter." % label)
        p.hinweis("Bitte wieder anstecken: " + label)
        p.status["1usb"] = "%s: Warte auf das Laufwerk ..." % label
        ende = time.time() + 600
        while time.time() < ende and not os.path.isdir(wurzel):
            time.sleep(1)
    return os.path.isdir(wurzel)


def schritt(funktion, *args):
    """Führt einen Schritt für eine Aufnahme aus. Ein Fehler betrifft nur diese Aufnahme. True, wenn er geklappt hat."""
    a = next(x for x in args if isinstance(x, dict))
    try:
        funktion(*args)
        return True
    except Exception as e:
        a["aktiv"] = False
        if funktion is kopieren and not os.path.isdir(args[0]):      # abgezogen: wieder_da() kümmert sich darum
            shutil.rmtree(a.get("arbeit", ""), ignore_errors=True)
            return False
        c = p.code("Aufnahme %s (%s): %s" % (a["name"], funktion.__name__, e))
        ort = ""
        if funktion is kopieren:              # eine halbe Kopie nützt nichts, das Original liegt auf dem Laufwerk
            shutil.rmtree(a.get("arbeit", ""), ignore_errors=True)
        elif os.path.isdir(a["arbeit"]):
            ort = " Die bisherigen Dateien bleiben in \"%s\"." % behalten(a["arbeit"], a["name"])
            if funktion is ablegen:
                ort += " Der nächste Start versucht das Ablegen noch einmal."
        p.melde("PROBLEM bei \"%s\": %s.%s Das Original auf dem Laufwerk ist unverändert." % (a["name"], e, ort) + c)
        p.hinweis("Problem bei: " + a["name"] + "." + c)
        return False


def kopieren(wurzel, a, neu):
    """Kopiert eine Aufnahme auf den Mac, sobald genug Speicher frei ist."""
    while True:
        aktiv = sum(x["bytes"] for x in neu if x.get("aktiv"))      # belegen noch Platz für ihre MP4
        if shutil.disk_usage(p.ROOT).free > a["bytes"] * 2 + aktiv + 3e9:
            break
        if not aktiv:
            raise RuntimeError("Auf dem Mac ist zu wenig Speicher frei")
        p.status["1usb"], neu[-1]["gewartet"] = a["text"] + ": Warte auf freien Speicher", True
        time.sleep(2)
    a["aktiv"] = True
    a["arbeit"] = os.path.join(p.ROOT, "_in_arbeit_usb_%d" % int(time.time() * 1000))
    unter = {"DVD-Video": "VIDEO_TS", "DVD-VR": "DVD_RTAV"}.get(a["art"], "")
    disc, kopiert = os.path.join(a["arbeit"], "disc"), [0]
    os.makedirs(os.path.join(disc, unter))
    selbes_volume = os.stat(wurzel).st_dev == os.stat(disc).st_dev

    def fs(n):
        kopiert[0] += n
        p.status["1usb"] = "%s: Kopiere %d %%" % (a["text"], 100 * kopiert[0] / max(a["bytes"], 1))
    a["lokal"] = []                           # Videos relativ zu disc
    for d in a["dateien"]:
        b = os.path.basename(d)
        z = os.path.join(unter, b.upper() if unter else b)
        quelle, ziel = os.path.join(wurzel, d), os.path.join(disc, z)
        if selbes_volume:                     # Ordner auf dem Mac: APFS-Klon, kostet weder Zeit noch Platz
            subprocess.run(["cp", "-cp", quelle, ziel], check=True, capture_output=True)
        else:
            p.kopiere_sicher(quelle, ziel, fs)
        if d in a["videos"]:
            a["lokal"].append(z)


def ablegen(label, a):
    """Legt eine umgewandelte Aufnahme ans Ziel."""
    a["arbeit"] = behalten(a["arbeit"], a["name"])
    ziel = p.ablegen(a["arbeit"], {"name": a["name"], "datum": "", "schlecht": None, "warnung": a.get("warnung", ""),
                                   "paare": [(v, m, "von %s, %s" % (label, h)) for v, m, h in a["paare"]]}, "3usb")
    p.status.pop("3usb", None)
    a["aktiv"], a["ok"] = False, True
    p.melde("FERTIG: \"%s\" liegt in \"%s\" (%s)." % (a["name"], kurz(ziel), ", ".join(
        "%s %s min" % (m, p.mmss(p.dauer(os.path.join(ziel, m)))) for m in dict.fromkeys(m for _, m, _ in a["paare"] if m))[:400]) + a.get("warnung", ""))


def behalten(arbeit, name):
    """Benennt den Arbeitsordner um, denn Ordner "_in_arbeit_*" löscht der nächste Start."""
    if not os.path.basename(arbeit).startswith("_in_arbeit_"):
        return arbeit
    ziel, i = os.path.join(p.ROOT, name), 2
    while os.path.exists(ziel):
        ziel, i = os.path.join(p.ROOT, "%s (%d)" % (name, i)), i + 1
    os.rename(arbeit, ziel)
    return ziel


def umwandeln(a):
    """Erzeugt die MP4 im Arbeitsordner. a["paare"]: [(Original relativ zu disc, MP4-Name, Hinweis)]"""
    name, disc, a["paare"] = a["name"], os.path.join(a["arbeit"], "disc"), []

    def mit_psfix(t, text):                   # Zeitstempel können mitten in der Datei neu beginnen, siehe PSFix
        ok, fehler = p.nachtraeglich_umwandeln(t, "2usb", text)
        if t.kapitel and os.path.exists(t.kapitel):
            os.remove(t.kapitel)
        if not ok:
            raise RuntimeError("Umwandlung von %s fehlgeschlagen. %s" % (os.path.basename(t.dateien[0]), fehler))
        a["warnung"] = a.get("warnung", "") + p.warnung(t)
        a["paare"] += [(os.path.relpath(d, disc), os.path.basename(t.ziel), a["art"]) for d in t.dateien]
    if a["art"] != "Videos":
        titel = p.titel_bilden(a["arbeit"], a["art"], a["lokal"], name)
        for i, t in enumerate(titel):
            mit_psfix(t, "%s: Wandle um %d/%d" % (a["text"], i + 1, len(titel)))
        return
    belegt = set()
    for i, v in enumerate(a["lokal"]):
        stamm, endung = os.path.splitext(v)
        m = name if len(a["lokal"]) == 1 else "%s - %s" % (name, re.sub(r'[:\\*?"<>|\[\]]', "-", stamm))
        if m.casefold() in belegt:            # Film.vob und Film.mpg im selben Ordner
            m += " (%s)" % endung[1:]
        belegt.add(m.casefold())
        quelle, ziel = os.path.join(disc, v), os.path.join(a["arbeit"], m + ".mp4")
        text = "%s: Wandle um %d/%d" % (a["text"], i + 1, len(a["lokal"]))
        try:
            if endung.lower() in (".vob", ".vro"):
                mit_psfix(p.Titel([quelle], None, ziel), text)
                continue
            p.status["2usb"] = text
            h = p.video_mp4(quelle, ziel, "2usb", text)
        except Exception as e:
            if len(a["lokal"]) == 1:
                raise
            if os.path.exists(ziel):          # abgebrochene MP4 nicht mit ablegen
                os.remove(ziel)
            p.melde("%s ließ sich nicht umwandeln, nur das Original wird gesichert." % v + p.code("%s: %s" % (v, e)))
            a["paare"].append((v, "", "nur Original, Umwandlung fehlgeschlagen"))
            continue
        if h == "unverändert":                # die MP4 ist schon das Original, nicht doppelt ablegen
            os.remove(quelle)
        a["paare"].append((v, m + ".mp4", h))


# ---------------------------------------------------------------- Auswahl im Hintergrund
def tastatur():
    """Die Eingabetaste im Fenster öffnet die Auswahl."""
    for _ in sys.stdin:
        if laeuft[0]:
            p.melde("Es wird noch eingelesen. Die Auswahl erscheint danach.")
        menue.set()


def auswahl_schleife():
    while True:
        menue.wait()
        menue.clear()
        try:
            wahl = quelle_waehlen()
            if not wahl:
                p.melde("Nichts ausgewählt. Die Eingabetaste öffnet die Auswahl wieder.")
            elif wahl[0] == "dvd":
                dvd_an.set()
            else:
                laeuft[0] = wahl[1]
                t = threading.Thread(target=einlesen, args=(wahl[1],), daemon=True)
                t.start()
                with p.lock:
                    p.nacharbeit.append(t)       # Ctrl+C wartet darauf
                t.join()
                p.melde("Die Eingabetaste öffnet die Auswahl für das nächste Laufwerk.")
        except Exception as e:
            p.melde("Fehler bei der Auswahl: %s." % e + p.code("Ausnahme bei der Auswahl: %s" % e))
        finally:
            laeuft[0] = None
            p.status.pop("0suche", None)


def start():
    """Beim Programmstart: Ist ein USB-Laufwerk da, erscheint die Auswahl. Sonst werden wie bisher gleich DVDs gelesen."""
    p.status["0suche"] = SUCHE
    bekannt = {pfad for _, pfad in volumes()}
    p.status.pop("0suche", None)
    if bekannt:
        menue.set()
    else:
        dvd_an.set()
    threading.Thread(target=auswahl_schleife, daemon=True).start()
    threading.Thread(target=tastatur, daemon=True).start()
    threading.Thread(target=neue_laufwerke, args=(bekannt,), daemon=True).start()


def neue_laufwerke(bekannt):
    """Wird später ein USB-Laufwerk angesteckt, erscheint die Auswahl von selbst."""
    punkte = None
    while True:
        time.sleep(3)
        try:
            jetzt = sorted(os.listdir("/Volumes"))
            if jetzt == punkte:
                continue                         # nichts Neues, diskutil nicht unnötig aufrufen
            punkte, da = jetzt, {pfad for _, pfad in volumes()}
            for pfad in da - bekannt - {laeuft[0]}:
                p.melde("Neues Laufwerk erkannt: \"%s\"." % os.path.basename(pfad))
                menue.set()
            bekannt = da
        except Exception:
            pass

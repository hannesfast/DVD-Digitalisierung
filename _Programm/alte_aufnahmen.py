# -*- coding: utf-8 -*-
"""Rettet Aufnahmen, die auf einer wiederbeschreibbaren DVD überspielt oder "gelöscht" wurden (Aufruf aus
dvd_digitalisieren.py).

Wird eine DVD-RW, DVD+RW oder DVD-RAM neu bespielt oder schnell formatiert, ändert sich oft nur ihr Anfang. Dahinter
liegt das alte Video noch, es steht nur in keinem Inhaltsverzeichnis mehr. suchen() liest deshalb Stichproben außerhalb
der bekannten Dateien und erkennt Video an der Kennung, mit der jeder Sektor eines DVD-Videos beginnt.
Nicht zu retten ist, was wirklich überschrieben ist, und alles auf einer DVD-RW, die das Laufwerk als leer meldet und
deren Sektoren es nicht herausgibt. Eine DVD-R lässt sich nur einmal beschreiben, dort wird nicht gesucht.

Diese Datei ist in beiden Fassungen des Programms gleich. p ist das Hauptprogramm, siehe einrichten().
"""
import os, re, shutil, struct, threading, time

p = None                         # Modul dvd_digitalisieren, gesetzt von einrichten()
S = 2048                         # Bytes je Sektor
KENNUNG = b"\x00\x00\x01\xba"    # Anfang jedes Sektors eines DVD-Videos
SCHRITT = 2048                   # Sektoren zwischen zwei Stichproben (4 MB, je nach Qualität ca. 4 bis 10 s Video)
PROBE = 16                       # Sektoren je Stichprobe
MIN_BYTES = 8 * 1024 * 1024      # kleinere Reste sind Menüs oder nur Sekunden lang
SUCHZEIT = 60                    # Sekunden Wartezeit an unlesbaren Stellen, danach endet die Suche


def einrichten(programm):
    global p
    p = programm


def wiederbeschreibbar(typ):
    return bool(re.match(r"DVD.*(RW|RAM)", typ or ""))


def belegt_von(lw, mp, plan):
    """[(erster Sektor, Sektoren)] aller Dateien auf der Disc. None, wenn sie nicht wiederbeschreibbar ist oder die Lage
    nicht zu ermitteln ist; dann wird nicht gesucht. plan: Lage der VOB bei einer Disc, die nicht eingehängt ist."""
    try:
        if not wiederbeschreibbar(p.disc_status(lw)[0]):
            return None
        if plan is not None:
            return list(plan.values())
        return [(ort // S, (n + S - 1) // S) for w, _, fs in os.walk(mp) for f in fs
                for _, ort, n in p.lage(os.path.join(w, f))]
    except Exception as e:
        p.notiz("Lage der Dateien unbekannt (%s), keine Suche nach alten Aufnahmen." % e)
        return None


def ende_der_disc(lw):
    """Zahl der Sektoren laut Laufwerk, auch die von leeren Spuren."""
    out = p.sh_laufwerk(["drutil", "-drive", lw, "trackinfo"]).stdout
    return max([int(a) + int(n) for a, n in re.findall(r"trackStartAddress:\s*(\d+).*?trackSize:\s*(\d+)", out, re.S)] or [0])


def freie_bereiche(belegt, ende):
    """Was zwischen den belegten Bereichen liegt: [(von, bis)], bis zählt nicht mehr dazu."""
    erg, pos = [], 0
    for a, n in sorted(belegt):
        if a > pos:
            erg.append((pos, min(a, ende)))
        pos = max(pos, a + n)
    return [(a, b) for a, b in erg + [(pos, ende)] if b - a >= MIN_BYTES // S]


def suchen(lies, bereiche, lw):
    """[(von, bis)] der Bereiche, in denen Stichproben Video gefunden haben, großzügig bis zur nächsten Stichprobe."""
    erg, fehlzeit, fehler, gut = [], 0.0, 0, 0
    gesamt, fertig = sum(b - a for a, b in bereiche), 0
    for von, bis in bereiche:
        beginn = letzter = None              # letzter: letzte Stichprobe mit Video
        for s in range(von, bis, SCHRITT):
            fertig += SCHRITT
            p.status["1lw%s" % lw] = "Laufwerk %s: Suche überspielte Aufnahmen %d %%" % (lw, min(99, 100 * fertig // max(gesamt, 1)))
            n, t = min(PROBE, bis - s), time.time()
            try:
                with p.Zugriff(lw):
                    b = lies(s * S, n * S)
            except OSError:
                b = None
            if b is None or len(b) < n * S:
                fehlzeit, fehler = fehlzeit + time.time() - t, fehler + 1
                if fehlzeit > SUCHZEIT or (not gut and fehler >= 12):      # leere Disc: das Laufwerk gibt nichts heraus
                    p.notiz("Suche nach alten Aufnahmen beendet: %d Stellen nicht lesbar." % fehler)
                    return erg + ([(beginn, min(bis, letzter + SCHRITT))] if beginn is not None else [])
                continue                     # unlesbar: weder Video noch Ende des Videos
            gut += 1
            if sum(b[i * S:i * S + 4] == KENNUNG for i in range(n)) * 4 >= n * 3:
                beginn, letzter = max(von, s - SCHRITT) if beginn is None else beginn, s
            elif beginn is not None:
                erg.append((beginn, s))
                beginn = None
        if beginn is not None:
            erg.append((beginn, min(bis, letzter + SCHRITT)))
    return erg


def ist_nav(b):
    """Navigationspaket: damit beginnt jeder Abschnitt (ca. 0,5 s) eines DVD-Videos."""
    return b[:4] == KENNUNG and b"\x00\x00\x01\xbf" in b[14:64]


def zerlegen(datei, ordner, nr):
    """Teilt einen gelesenen Bereich in einzelne Aufnahmen (dazwischen liegen Inhaltsverzeichnisse) und schneidet
    alles davor und danach ab. Schreibt sie als "Alte Aufnahme 1.VOB" usw. und gibt die Dateien zurück."""
    stuecke, beginn, ende = [], None, 0      # Sektoren; Nullen (unlesbar) beenden eine Aufnahme nicht
    nav = None
    with open(datei, "rb") as f:
        i = 0
        for block in iter(lambda: f.read(1024 * S), b""):
            for k in range(0, len(block), S):
                kopf = block[k:k + 64]
                if kopf[:4] == KENNUNG:
                    if beginn is None:
                        beginn, nav = i, None
                    if nav is None and ist_nav(kopf):
                        nav = i
                    ende = i + 1
                elif beginn is not None and any(block[k:k + S]):
                    stuecke.append((beginn, ende, nav))
                    beginn = None
                i += 1
        if beginn is not None:
            stuecke.append((beginn, ende, nav))
        erg = []
        for a, e, n in stuecke:
            if n is not None:                # mit einem vollständigen Abschnitt beginnen
                a = n
            if (e - a) * S < MIN_BYTES:
                continue
            ziel = os.path.join(ordner, "Alte Aufnahme %d.VOB" % (nr + len(erg)))
            f.seek(a * S)
            with open(ziel, "wb") as o:
                rest = (e - a) * S
                while rest:
                    b = f.read(min(rest, 8 << 20))
                    o.write(b)
                    rest -= len(b)
            erg.append(ziel)
    return erg


def retten(lw, dev, belegt, name_fragen):
    """Sucht auf der Disc im Laufwerk nach alten Aufnahmen und liest sie. Umgewandelt wird danach im Hintergrund.
    name_fragen() liefert den Namen und darf warten. Gibt die Zahl der Aufnahmen zurück. Ein Fehler hier darf die
    eigentliche Sicherung nie stören, deshalb kommt keine Ausnahme heraus."""
    leser = f = None
    ordner = os.path.join(p.ROOT, "_in_arbeit_alt_lw%s_%d" % (lw, int(time.time() * 1000)))
    try:
        ende = ende_der_disc(lw)
        bereiche = freie_bereiche(belegt, ende)
        if not bereiche:
            return 0
        try:
            leser = p.Direktleser(lw, dev)
            lies = leser.lies
        except OSError as e:
            p.notiz("Direktes Lesen nicht möglich (%s)." % e)
            f = os.open("/dev/r" + os.path.basename(dev), os.O_RDONLY)

            def lies(pos, n):
                os.lseek(f, pos, 0)
                return os.read(f, n)
        funde = [(a, b) for a, b in suchen(lies, bereiche, lw) if (b - a) * S >= MIN_BYTES]
        p.notiz("Suche nach alten Aufnahmen: %d Sektoren, frei %s, Video in %s" % (ende, bereiche, funde))
        if not funde:
            return 0
        gesamt = sum(b - a for a, b in funde) * S
        if shutil.disk_usage(p.ROOT).free < gesamt * 4 + 3e9:
            p.melde("Auf der Disc liegt noch altes Video (%.1f GB), aber auf dem Mac ist zu wenig Speicher frei. Bitte Platz "
                    "schaffen und die Disc noch einmal einlegen." % (gesamt / 1e9), lw)
            return 0
        p.melde("Auf der Disc liegt noch älteres Video, das überspielt oder gelöscht wurde (bis zu %.1f GB). Es wird jetzt "
                "gerettet, das dauert ca. %d min." % (gesamt / 1e9, gesamt / 3e6 / 60 + 1), lw)
        disc = os.path.join(ordner, "disc")
        os.makedirs(disc)
        stand, dateien, gelesen, schlecht = p.Lesestand(lw), [], [0], 0
        for a, b in funde:
            roh = os.path.join(ordner, "roh.bin")
            with open(roh, "wb") as o:
                def schreib(x):
                    o.write(x)
                    gelesen[0] += len(x)
                    p.status["1lw%s" % lw] = "Laufwerk %s: Rette alte Aufnahmen %d %%" % (lw, 100 * gelesen[0] / gesamt)
                schlecht += p.sicher_lesen(lambda pos, n: lies(a * S + pos, n), (b - a) * S, schreib, stand)
            dateien += zerlegen(roh, disc, len(dateien) + 1)
            os.remove(roh)
        if not dateien:
            p.melde("Das alte Video ist nur noch in Bruchstücken von wenigen Sekunden da und wird nicht gesichert.", lw)
            shutil.rmtree(ordner, ignore_errors=True)
            return 0
        if schlecht:
            p.melde("Beim Retten waren %.1f MB unlesbar, das Video hat dort Aussetzer." % (schlecht / 1e6), lw)
        t = threading.Thread(target=p.mit_notiz(fertigstellen), args=(ordner, dateien, name_fragen), daemon=True)
        with p.lock:
            p.nacharbeit.append(t)           # Ctrl+C wartet darauf
        t.start()
        return len(dateien)
    except Exception as e:
        shutil.rmtree(ordner, ignore_errors=True)
        p.melde("Die Suche nach überspielten Aufnahmen ist fehlgeschlagen: %s." % e + p.code("Alte Aufnahmen: %s" % e), lw)
        return 0
    finally:
        if leser:
            leser.zu()
        if f is not None:
            os.close(f)


def fertigstellen(ordner, dateien, name_fragen):
    """Wandelt die geretteten Aufnahmen um und legt sie in einem eigenen Ordner ab."""
    sl, name = "2alt%d" % int(time.time() * 1000), "Alte Aufnahmen"
    try:
        p.status[sl] = "Alte Aufnahmen: Warte auf den Namen ..."
        name = name_fragen()
        ziel, i = os.path.join(p.ROOT, name), 2
        with p.lock:                         # "_in_arbeit_*" löscht der nächste Start, das Gerettete soll bleiben
            while os.path.exists(ziel):
                ziel, i = os.path.join(p.ROOT, "%s (%d)" % (name, i)), i + 1
            os.rename(ordner, ziel)
        ordner, disc, paare, gut = ziel, os.path.join(ziel, "disc"), [], 0
        for nr, d in enumerate(dateien, 1):
            v = os.path.basename(d)
            m = name + (" - Teil %d" % nr if len(dateien) > 1 else "") + ".mp4"
            t = p.Titel([os.path.join(disc, v)], None, os.path.join(ordner, m))
            t.video = p.kodierer()
            ok, fehler = p.nachtraeglich_umwandeln(t, sl, "%s: Wandle um %d/%d" % (name[:30], nr, len(dateien)))
            gut += ok
            if not ok:
                if os.path.exists(t.ziel):
                    os.remove(t.ziel)
                p.melde("%s ließ sich nicht umwandeln, nur das Original wird gesichert. %s" % (v, fehler))
            paare.append((v, m if ok else "", "gerettete alte Aufnahme"))
        if not gut:
            raise RuntimeError("keine der geretteten Aufnahmen ließ sich umwandeln")
        ziel = p.ablegen(ordner, {"name": name, "datum": "", "schlecht": None, "paare": paare}, sl)
        p.melde("FERTIG: %d alte Aufnahme(n) gerettet, in \"%s\"." % (gut, os.path.basename(ziel)))
        p.hinweis("Alte Aufnahmen gerettet: " + name)
    except Exception as e:
        p.melde("PROBLEM bei \"%s\": %s. Die geretteten Dateien bleiben in \"%s\"." % (name, e, ordner)
                + p.code("Alte Aufnahmen %s: %s" % (name, e)))
        p.hinweis("Problem bei: " + name)
    finally:
        p.status.pop(sl, None)


def nur_alte(lw, dev, typ):
    """Für Discs ohne aktuelle Aufnahme (leer oder formatiert)."""
    if not wiederbeschreibbar(typ):
        return
    with p.lock:                             # ab hier wird gelesen, ein Neustart des Laufwerks würde das abbrechen
        p.reset_erlaubt.discard(lw)
    p.melde("Auf einer wiederbeschreibbaren Disc kann noch eine gelöschte Aufnahme liegen. Das wird jetzt geprüft.", lw)

    def name():
        with p.dialoglock:
            return p.frage_name("DVD gelöschte Aufnahme", "Auf der gelöschten Disc wurde altes Video gefunden.", None)[0]
    if not retten(lw, dev, [], name):
        p.melde("Es wurde keine alte Aufnahme gerettet.", lw)

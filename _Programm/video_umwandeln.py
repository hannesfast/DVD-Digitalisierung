#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""Wandelt einzelne Videos von Daten-Discs in MP4 (H.264 + AAC) um, die auch das iPhone abspielt."""
import calendar, json, os, re, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dvd_digitalisieren as dvd                      # ffmpeg_ende, dauer

X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"]
AAC = ["-c:a", "aac_at", "-b:a", "192k"]
VT = ["-c:v", "h264_videotoolbox", "-q:v", "60", "-pix_fmt", "yuv420p"]      # Hardware-Kodierer des Macs
# Was das iPhone direkt abspielt. Halbbilder (1080i aus MTS) zeigt es nicht an, nur den Ton.
IPHONE_BEHAELTER = ("mp4", "m4v", "mov", "3gp")
IPHONE_BILD = {"h264": ("yuv420p", "yuvj420p"), "hevc": ("yuv420p", "yuvj420p", "yuv420p10le")}
IPHONE_TON = ("aac", "mp3", "alac", "ac3", "eac3", "apple_apac", "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be")
STILLSTAND = 15 * 60               # so lange darf ffmpeg ohne Fortschritt bleiben
HALBBILDER = ("tt", "bb", "tb", "bt")
anzeige = {}                       # Statuszeile, wird von dvd_digitalisieren.py gesetzt


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def pruefen(p):
    """ffprobe-Angaben einer Datei; None, wenn ffprobe sie nicht lesen kann (z. B. Datei ohne moov-Atom)."""
    r = sh(["ffprobe", "-v", "error", "-show_entries",
            "stream=index,codec_type,codec_name,codec_tag_string,pix_fmt,field_order,width,height,channels,sample_rate"
            ":stream_disposition=attached_pic:format=duration:format_tags=creation_time", "-of", "json", p])
    try:
        j = json.loads(r.stdout)
        dauer = float(j["format"].get("duration") or 0)
    except (ValueError, KeyError):
        return None
    st = j.get("streams", [])
    # Vorschaubilder, die manche Container als Videospur führen, zählen nicht
    v = next((s for s in st if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    return {"dauer": dauer, "datum": j["format"].get("tags", {}).get("creation_time", ""),
            "video": v and {"codec": v.get("codec_name", ""), "pix": v.get("pix_fmt", ""), "fo": v.get("field_order", ""),
                            "tag": v.get("codec_tag_string", ""),
                            "b": v.get("width", 0), "h": v.get("height", 0)},
            "ton": [{"i": s["index"], "codec": s.get("codec_name", ""), "kanaele": s.get("channels"),
                     "hz": s.get("sample_rate")} for s in st if s.get("codec_type") == "audio"]}


def hev1(v):
    """HEVC mit der Kennung hev1 statt hvc1 zeigt Apple nicht an."""
    return v["codec"] == "hevc" and (v.get("tag") or "").lower() == "hev1"


def iphone_tauglich(endung, info):
    v = info["video"]
    return (endung in IPHONE_BEHAELTER and v["pix"] in IPHONE_BILD.get(v["codec"], ()) and v["fo"] not in HALBBILDER
            and not hev1(v) and all(a["codec"] in IPHONE_TON for a in info["ton"]))


def ffmpeg_cmd(eingang, ziel, extra, pipe=False, amap="0:a:0?"):
    cmd = ["nice", "-n", "10", "ffmpeg", "-hide_banner", "-v", "error", "-y",
           "-fflags", "+genpts+discardcorrupt", "-err_detect", "ignore_err"]
    cmd += ["-f", "mpeg", "-analyzeduration", "20M", "-probesize", "20M", "-i", "pipe:0"] if pipe else \
           ["-nostdin", "-analyzeduration", "50M", "-probesize", "50M", "-i", eingang]
    # 0:V:0 (großes V) überspringt eingebettete Vorschaubilder, die manche Container als Videospur führen
    return cmd + ["-map", "0:v:0" if pipe else "0:V:0"] + (["-map", amap] if amap else []) + ["-sn", "-dn"] + extra + \
        ["-progress", "pipe:2", "-nostats", "-movflags", "+faststart", ziel]


def utc_datum(text, mtime):
    """creation_time für die MP4, in UTC, wie Apple Fotos es erwartet. MOV und WMV speichern UTC mit "Z";
    AVI speichert die Ortszeit der Kamera ohne Zeitzone (z. B. "2009-07-12 09:29:48" oder "2011-06-10/ 09:12  "), die als Zeit der Zeitzone
    des Macs gilt. Fehlt das Datum oder ist es unbrauchbar (z. B. 1904 oder 1970), gilt das Dateidatum."""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)(?:[ T]|/ ?)(\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?\s*(Z|[+-]\d\d:?\d\d)?",
                 (text or "").strip())
    # Jahre nach dem laufenden sind ein falsch gestellter Kamerakalender; Monat 0 o. Ä. löst ValueError aus
    if m and "1990" < m.group(1) <= time.strftime("%Y") and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31:
        try:
            t6 = tuple(int(x or 0) for x in m.groups()[:6])
            zone = m.group(7)
            if zone is None:
                t = time.mktime(t6 + (0, 0, -1))                      # Ortszeit, Sommerzeit wird berücksichtigt
            else:
                t = calendar.timegm(t6 + (0, 0, 0))
                if zone != "Z":
                    z = zone.replace(":", "")
                    t -= (int(z[1:3]) * 3600 + int(z[3:5]) * 60) * (1 if z[0] == "+" else -1)
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
        except (ValueError, OverflowError):
            pass
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))


def video_umwandeln(job, tmp, schluessel, text, hardware):
    q, info = job["quellen"][0], job["info"]
    v, soll = info["video"], info["dauer"]
    # Tonspur: die erste echte (manche Kameras schreiben leere Schein-Spuren mit 0 Kanälen oder 0 Hz davor)
    # (zuerst eine mit vollständigen Angaben, sonst eine, bei der nur Angaben fehlen)
    ton = next((a for a in info["ton"] if a["kanaele"] and a["hz"] not in (None, "", "0")), None) or \
        next((a for a in info["ton"] if a["kanaele"] != 0 and a["hz"] != "0"), None)
    amap = "0:%d" % ton["i"] if ton else None
    filter_liste = ["bwdif=mode=send_field:parity=auto:deint=all"] if v["fo"] in HALBBILDER else []
    if v["b"] % 2 or v["h"] % 2:
        filter_liste.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")    # libx264 mit yuv420p braucht gerade Maße
    vf = ["-vf", ",".join(filter_liste)] if filter_liste else []
    kodierer_liste = [VT, X264] if hardware else [X264]     # geht die Hardware nicht, dann libx264
    if hev1(v) and not filter_liste and v["pix"] in IPHONE_BILD["hevc"]:
        # Bild ist in Ordnung, nur die Kennung falsch: Bild unverändert übernehmen, nur Kennung hvc1 setzen
        kodierer_liste = [["-c:v", "copy", "-tag:v", "hvc1"], X264]
    extra = list(AAC)
    if ton and str(ton["hz"]).isdigit() and int(ton["hz"]) < 22050:
        extra += ["-ar", "44100"]      # alte Kameras nehmen z. B. mit 7875 Hz auf; das nimmt der AAC-Kodierer nicht an
    # Aufnahmedatum für Apple Fotos aus dem Original (AVI: das übernimmt ffmpeg nicht von selbst), siehe utc_datum
    extra += ["-metadata", "creation_time=" + utc_datum(info["datum"], job["mtime"])]
    letzter = ""
    for kodierer in kodierer_liste:
        p = subprocess.Popen(ffmpeg_cmd(q, tmp, vf + kodierer + extra, amap=amap), stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE)
        rc, err = dvd.ffmpeg_ende(p, schluessel, text, soll, anzeige, STILLSTAND)
        ist = dvd.dauer(tmp) if os.path.exists(tmp) else 0
        if rc == 0 and ist > 0 and (soll <= 0 or abs(ist - soll) < max(2, soll * 0.02)):
            neu = pruefen(tmp)
            if not neu or not neu["video"] or (ton and not neu["ton"]):
                letzter = "Ergebnis ohne %s" % ("Ton" if neu and neu["video"] else "Bild")
                continue
            # Bei langen Videos sind 2 % mehr als eine Minute: annehmen, aber mit Hinweis
            return ist, ("Hinweis: Länge %.0f s statt %.0f s, bitte kurz ansehen" % (ist, soll)
                         if soll > 0 and abs(ist - soll) > max(2, soll * 0.005) else "")
        letzter = "ffmpeg: %s (Länge %.0f s statt %.0f s)" % (err[-200:], ist, soll)
    raise RuntimeError(letzter)

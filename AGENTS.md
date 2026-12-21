# DVD-Digitalisierung

Python-Programm für macOS, das Camcorder-DVDs, DVD-Video und Daten-Discs einliest und in MP4 und JPG umwandelt. Es gibt keine Tests im Ordner und keine Abhängigkeiten außer ffmpeg (Homebrew), Python 3.9 aus /usr/bin und clang (Command Line Tools).

## Dateien
- `DVD digitalisieren.command` installiert beim ersten Mal Homebrew, Command Line Tools und ffmpeg, falls sie fehlen, und startet `_Programm/dvd_digitalisieren.py`. Darin steckt der ganze Ablauf.
- `_Programm/video_umwandeln.py` wandelt einzelne Videos von Daten-Discs um.
- `_Programm/dvdlese.c` liest Sektoren per SCSI am Mac vorbei, damit Kratzer nur Sekunden kosten. `_Programm/dvdreset.c` meldet ein hängendes USB-Laufwerk neu an. Das Programm übersetzt beide bei Bedarf nach `~/Library/Application Support/DVD-Digitalisierung/`, weil macOS den Laufwerkszugriff aus Ordnern wie Downloads verweigert.
- Fertige Dateien liegen in `Output/` (`ZIEL_DIR`), Protokolle, Listen und Zwischenstände in `Protokolle/` (`ROOT`). Beide Ordner legt das Programm neben sich an.

## Bei einem Fehlercode (F001 usw.)
Zuerst `fehlercodes.txt` lesen, dann die Datei der Disc in `disc_inhalte/`, dann `protokoll.txt`. Alle liegen in `ROOT`.

## Ablauf je Disc
1. `_disc_erkennen()` bestimmt die Art der Disc. Hängt das Laufwerk dabei länger als 30 s, startet `laufwerk_neu_anmelden()` es neu, und `direkt_bearbeiten()` liest die Disc, ohne dass macOS sie einhängt.
2. `_disc_bearbeiten()` liest DVD-Video, `daten_disc()` Fotos und Videos, `nicht_finalisiert_lesen()` nicht finalisierte Discs. `sicher_lesen()` überspringt Schadstellen und füllt sie mit Nullen.
3. `Strom` wandelt schon während des Lesens um, `_abschliessen()` prüft die Länge und legt alles ab.
4. Nur Discs mit Lücken werden gemerkt (`lesefehler.json`, `beschaedigte_dateien.json`) und beim nächsten Einlegen verbessert. Sonst gibt es keinen Vergleich mit früheren Discs.

## Fallstricke
- Camcorder-Discs setzen die Zeitstempel in jeder Zelle auf 0 zurück. `PSFix` korrigiert das anhand der IFO.
- Ein Lesefehler dauert über das Dateisystem ca. 2 min, über `dvdlese` höchstens ca. 9 s (gemessen mit einem Laufwerk).
- Während `Direktleser` liest, ist die Disc ausgehängt, und `/dev/diskN` fehlt.
- `dvdlese` und `dvdreset` arbeiten nur mit genau einem Laufwerk. Mit mehreren, oder wenn ein Laufwerk die Befehle nicht kennt, liest das Programm über das Dateisystem weiter.
- Ein laufendes Programm nutzt die alte Fassung bis zum Neustart. Der Start löscht alle Ordner `_in_arbeit_*`.

## Laufwerke
Das Programm fragt kein bestimmtes Modell ab. Mit echten Discs lief es bisher nur mit einem Samsung SE-208AB auf einem Mac mit Apple-Chip und macOS 27. Ungetestet sind andere Laufwerke, der Rückfall auf READ(10) in `dvdlese.c` und Blu-ray-Laufwerke in `dvdreset.c`. Mit Daten-Discs ist der automatische Neustart ebenfalls ungetestet.

## Einstellungen oben in `dvd_digitalisieren.py`
`VIDEO` (Qualität), `FILTER`, `ORIGINALE_BEHALTEN`, `ZIEL_DIR`. Weiter unten stehen `AUFGEBEN` (höchste Wartezeit an Kratzern je Disc), `NEU_ANMELDEN_NACH` und `ERINNERUNG_LISTE` (Hinweise aufs iPhone, ausgeschaltet).

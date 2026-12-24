#!/bin/zsh
# Startet die DVD-Digitalisierung. Doppelklick genügt.
#
# Beim ersten Mal installiert dieses Skript, was auf dem Mac noch fehlt:
#   1. die Command Line Tools von Apple (Python und clang)
#   2. eine Paketverwaltung: Homebrew (https://brew.sh) ab macOS 15, MacPorts (https://www.macports.org) auf macOS 13 und
#      14, weil Homebrew dort keine fertigen Programme mehr anbietet
#   3. ffmpeg (wandelt die Videos um)
# Ist alles da, wird nichts installiert, und das Programm startet sofort, auch ohne Internet.

cd "$(dirname "$0")" || exit 1
printf '\e]0;DVD-Digitalisierung\a'
export PATH="/opt/homebrew/bin:/usr/local/bin:/opt/local/bin:$PATH"
macos="$(sw_vers -productVersion)"
macos="${macos%%.*}"

abbruch() {
  echo
  echo "Die Einrichtung ist nicht fertig geworden: $1"
  echo "Bitte die Internetverbindung prüfen und das Programm noch einmal doppelklicken. Es macht dort weiter."
  exit 1
}

ffmpeg_da() { command -v ffmpeg && command -v ffprobe; } >/dev/null

if (( macos < 13 )) && ! ffmpeg_da; then
  echo "Dieses Programm braucht macOS 13 oder neuer. Auf diesem Mac läuft macOS $macos."
  exit 1
fi

# ffmpeg fehlt und Homebrew auch: erst Homebrew mit dem offiziellen Installationsskript einrichten
if (( macos >= 15 )) && ! ffmpeg_da && ! command -v brew >/dev/null; then
  echo "Erster Start: Das Programm richtet jetzt Homebrew ein. Das dauert je nach Internet 5 bis 30 Minuten."
  echo "Homebrew fragt nach dem Passwort dieses Macs (beim Tippen ist nichts zu sehen) und wartet dann auf die Eingabetaste."
  echo
  skript="$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || abbruch "Homebrew ließ sich nicht laden."
  /bin/bash -c "$skript" || abbruch "Homebrew ließ sich nicht installieren."
  command -v brew >/dev/null || abbruch "Homebrew wurde nicht gefunden."
fi

# Command Line Tools: enthalten Python und clang. Meist hat Homebrew sie schon mitgebracht
if ! xcode-select -p >/dev/null 2>&1; then
  echo "Es fehlen noch die Command Line Tools von Apple. Bitte im Fenster, das sich öffnet, auf \"Installieren\" klicken."
  xcode-select --install >/dev/null 2>&1
  echo "Warte, bis die Installation fertig ist ..."
  until xcode-select -p >/dev/null 2>&1; do sleep 5; done
fi
/usr/bin/python3 -c "" || abbruch "Python startet nicht."

# macOS 13 und 14: MacPorts mit dem offiziellen Installationspaket. Die Prüfsummen stehen auf der Seite der Fassung 2.12.7
# (MacPorts-2.12.7.chk.txt); weicht die Datei ab, wird sie nicht installiert.
if (( macos < 15 )) && ! ffmpeg_da; then
  if ! command -v port >/dev/null; then
    case "$macos" in
      13) paket="MacPorts-2.12.7-13-Ventura.pkg"; summe="89c71950329c073e8be9e0ace89081b73d021a00deaa2b885ce0974ed06990fe" ;;
      14) paket="MacPorts-2.12.7-14-Sonoma.pkg"; summe="6e6e8a96f051035b34bf5e4c48f889370056f6139f05029dbc20bedfd1b65c4a" ;;
    esac
    echo "Erster Start: Das Programm richtet jetzt MacPorts ein. Dafür fragt der Mac nach dem Passwort (beim Tippen ist nichts zu sehen)."
    tmp="$(mktemp -d)"
    curl -fL --progress-bar -o "$tmp/$paket" "https://github.com/macports/macports-base/releases/download/v2.12.7/$paket" || abbruch "MacPorts ließ sich nicht laden."
    [[ "$(shasum -a 256 "$tmp/$paket" | cut -d' ' -f1)" == "$summe" ]] || abbruch "Die MacPorts-Datei ist beschädigt."
    sudo installer -pkg "$tmp/$paket" -target / || abbruch "MacPorts ließ sich nicht installieren."
    rm -rf "$tmp"
    command -v port >/dev/null || abbruch "MacPorts wurde nicht gefunden."
  fi
  echo "Installiere ffmpeg (nur beim ersten Mal). Meist dauert das einige Minuten. Muss der Mac Teile selbst übersetzen, kann es Stunden dauern."
  sudo port -N selfupdate || abbruch "MacPorts ließ sich nicht aktualisieren."
  sudo port -N install ffmpeg || abbruch "ffmpeg ließ sich nicht installieren."
fi

if ! ffmpeg_da; then
  echo "Installiere ffmpeg (nur beim ersten Mal, einige Minuten) ..."
  brew install ffmpeg || abbruch "ffmpeg ließ sich nicht installieren."
fi

exec /usr/bin/python3 -u "_Programm/dvd_digitalisieren.py"

#!/bin/zsh
# Startet die DVD-Digitalisierung. Doppelklick genügt.
#
# Beim ersten Mal installiert dieses Skript, was auf dem Mac noch fehlt:
#   1. Homebrew (Paketverwaltung, https://brew.sh) und dabei die Command Line Tools von Apple (Python und clang)
#   2. ffmpeg (wandelt die Videos um)
# Ist alles da, wird nichts installiert, und das Programm startet sofort, auch ohne Internet.

cd "$(dirname "$0")" || exit 1
printf '\e]0;DVD-Digitalisierung\a'
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

abbruch() {
  echo
  echo "Die Einrichtung ist nicht fertig geworden: $1"
  echo "Bitte die Internetverbindung prüfen und das Programm noch einmal doppelklicken. Es macht dort weiter."
  exit 1
}

# ffmpeg fehlt und Homebrew auch: erst Homebrew mit dem offiziellen Installationsskript einrichten
if ! { command -v ffmpeg && command -v ffprobe; } >/dev/null && ! command -v brew >/dev/null; then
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

if ! { command -v ffmpeg && command -v ffprobe; } >/dev/null; then
  echo "Installiere ffmpeg (nur beim ersten Mal, einige Minuten) ..."
  brew install ffmpeg || abbruch "ffmpeg ließ sich nicht installieren."
fi

exec /usr/bin/python3 -u "_Programm/dvd_digitalisieren.py"

# DVD-Digitalisierung für den Mac

Dieses Programm macht aus DVDs und CDs mit Videos oder Fotos normale MP4- und JPG-Dateien. Es ist vor allem für DVDs aus Camcordern gedacht, auch für zerkratzte und für solche, die in der Kamera nie abgeschlossen wurden. Kopiergeschützte Kauf-DVDs liest es nicht. Der Mac sollte mindestens macOS 15 haben.

## So geht es

1. **DVD digitalisieren.command** doppelklicken und das Fenster offen lassen.
2. Disc einlegen und den Namen eintragen, zum Beispiel "2009 Geburtstag Anna".
3. Sobald die Disc herauskommt, kann die nächste hinein. Fertig ist alles, wenn "FERTIG" im Fenster steht.

Die Dateien liegen danach im Ordner **Output** direkt neben dem Programm. Neben der MP4 speichert das Programm dort immer auch die Originaldateien der DVD (VOB, IFO, BUP) unverändert im Unterordner "DVD". Bei Foto- und Datendiscs liegen umgewandelte Originale im Unterordner "Originale".

Hat eine Disc Kratzer, überspringt das Programm die schlechten Stellen. Man kann sie dann reinigen und noch einmal einlegen. Wird das Ergebnis besser, ersetzt es die alte Fassung.

## Beim ersten Mal

1. Den ganzen Ordner an einen Platz mit viel freiem Speicher legen, zum Beispiel in den Benutzerordner. Jede DVD braucht mehrere GB.
2. **DVD digitalisieren.command** doppelklicken. macOS blockiert es zuerst, weil es aus dem Internet kommt. Dann in den Systemeinstellungen unter "Datenschutz & Sicherheit" auf "Dennoch öffnen" klicken und noch einmal doppelklicken.
3. Das Programm installiert selbst, was noch fehlt (Homebrew, die Command Line Tools von Apple und ffmpeg). Dafür braucht es Internet und das Passwort des Macs. Das kann bis zu einer halben Stunde dauern.
4. Fragt macOS nach Zugriffsrechten für das Terminal, bitte erlauben.

Ab dem zweiten Mal startet das Programm sofort.

## Was in dem Ordner liegt

| Name | Inhalt |
| --- | --- |
| DVD digitalisieren.command | startet das Programm |
| Output | die fertigen Videos und Fotos (entsteht beim ersten Start) |
| Protokolle | Meldungen und Einzelheiten zu Fehlercodes wie F001 (entsteht beim ersten Start) |
| _Programm | das eigentliche Programm |
| AGENTS.md, CLAUDE.md | technische Beschreibung, auch für KI-Assistenten wie Claude |

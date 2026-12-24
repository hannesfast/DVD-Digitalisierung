# DVD-Digitalisierung für den Mac

Dieses Programm macht aus DVDs und CDs mit Videos oder Fotos normale MP4- und JPG-Dateien. Es ist vor allem für DVDs aus Camcordern gedacht, auch für zerkratzte und für solche, die in der Kamera nie abgeschlossen wurden. Kopiergeschützte Kauf-DVDs liest es nicht. Der Mac braucht macOS 13 oder neuer.

## So geht es

1. **DVD digitalisieren.command** doppelklicken und das Fenster offen lassen.
2. Disc einlegen und den Namen eintragen, zum Beispiel "2009 Geburtstag Anna".
3. Sobald die Disc herauskommt, kann die nächste hinein. Fertig ist alles, wenn "FERTIG" im Fenster steht.

### Videos von einem USB-Stick

Steckt beim Start ein USB-Stick oder eine externe Platte am Mac, fragt das Programm, von welchem Laufwerk es lesen soll. Wird ein Stick später angesteckt, erscheint die Auswahl von selbst, und mit der Eingabetaste lässt sie sich jederzeit öffnen. Über "Anderer Ordner ..." geht auch ein Ordner auf dem Mac.

Auf einem Stick dürfen mehrere Aufnahmen liegen, zum Beispiel fünf digitalisierte Videokassetten:

- Jeder Ordner gilt als eigene Aufnahme, auch wenn die VOB-Dateien darin überall gleich heißen.
- Liegen in einem Ordner mehrere einzelne Videodateien, wird aus jeder eine eigene MP4.
- Dateien, die ohne Ordner auf dem Stick liegen, werden einzeln behandelt.

Das Programm zeigt alle gefundenen Aufnahmen zum Ankreuzen und fragt am Anfang nach allen Namen. Liegt eine Aufnahme doppelt auf dem Stick, als DVD-Dateien (VOB) und als gleich lange MP4 im selben Ordner, ist nur die VOB-Fassung angekreuzt, denn daraus entsteht meist das bessere Video. Ist eine Aufnahme kürzer als im Inhaltsverzeichnis der DVD, warnt das Programm am Ende. Danach läuft es allein weiter und meldet, sobald der Stick kopiert ist und ausgeworfen werden kann; umgewandelt wird dann auf dem Mac. Der Stick wird dabei nicht verändert. Es geht jeder Stick, den der Mac im Finder anzeigt. Fotos auf dem Stick werden nicht mitgesichert.

### Überspielte und gelöschte Aufnahmen

Bei wiederbeschreibbaren Discs (DVD-RW, DVD+RW, DVD-RAM) sucht das Programm von selbst nach altem Video, das überspielt oder gelöscht wurde. Findet es etwas, speichert es das getrennt von der aktuellen Aufnahme in einem eigenen Ordner mit dem Zusatz "alte Aufnahme". Das klappt nur für Teile, über die noch nichts Neues geschrieben wurde. Meldet das Laufwerk eine DVD-RW als ganz leer, ist meist nichts mehr zu holen. Fotos rettet das Programm auf diesem Weg nicht. Die Disc wird dabei nicht verändert.

Bei Discs von Kunden bitte beachten: Es können Aufnahmen auftauchen, die jemand absichtlich gelöscht hat.

### Ergebnis

Die Dateien liegen danach im Ordner **Output** direkt neben dem Programm. Neben der MP4 speichert das Programm dort immer auch die Originaldateien der DVD (VOB, IFO, BUP) unverändert im Unterordner "DVD". Bei Foto- und Datendiscs liegen umgewandelte Originale im Unterordner "Originale".

Hat eine Disc Kratzer, überspringt das Programm die schlechten Stellen. Man kann sie dann reinigen und noch einmal einlegen. Wird das Ergebnis besser, ersetzt es die alte Fassung.

## Beim ersten Mal

1. Den ganzen Ordner an einen Platz mit viel freiem Speicher legen, zum Beispiel in den Benutzerordner. Jede DVD braucht mehrere GB.
2. **DVD digitalisieren.command** doppelklicken. macOS blockiert es zuerst, weil es aus dem Internet kommt. Dann in den Systemeinstellungen unter "Datenschutz & Sicherheit" auf "Dennoch öffnen" klicken und noch einmal doppelklicken.
3. Das Programm installiert selbst, was noch fehlt (die Command Line Tools von Apple, ffmpeg und dafür Homebrew, auf macOS 13 und 14 stattdessen MacPorts). Dafür braucht es Internet und das Passwort des Macs. Das kann bis zu einer halben Stunde dauern, auf macOS 13 und 14 in ungünstigen Fällen länger.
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

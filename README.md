# VICE 3.11 – erweiterter Fork

Inoffizieller Fork des Commodore-Emulators [VICE](https://vice-emu.sourceforge.io/), basierend auf
dem **Release 3.11**. Er ergänzt vor allem einen CRT-Shader für Windows und die Fernsteuerung durch
KI-Assistenten und andere Werkzeuge.

> Die Änderungen liegen im Branch [`work/3.11`](https://github.com/Maxlide/vice/tree/work/3.11).
> Der Code im Branch `main` entspricht dem Original.

## Unterschiede zum Original

| Bereich | Original VICE 3.11 | Dieser Fork |
|---|---|---|
| **CRT-Shader** (Windows, GTK3) | nicht vorhanden | Scanlines, Phosphorstreifen und Wölbung, von der GPU berechnet |
| **Bild drehen** (Windows, GTK3) | Option ausgegraut | 90° im Uhrzeigersinn |
| **Bildausgabe** (Windows, GTK3) | DirectX 11, älteres Blit-Modell | DirectX 11 mit Flip-Modell, Voraussetzung für variable Bildraten (VRR) |
| **Bedienung durch KI** | nicht vorhanden | MCP-Server, mit dem z. B. Claude VICE bedient |
| **Binärmonitor** | Befehlssatz von 3.11 | acht zusätzliche Befehle und mehrere Fehlerkorrekturen |
| **Bauen unter Windows** | Schritte von Hand | ein Skript: `build-vice.ps1` |

Die Emulation der Rechner selbst ist unverändert. Die neuen Grafikfunktionen gibt es nur in der
GTK3-Version unter Windows, unter Linux und macOS sowie in der SDL-Version bleibt die Bildausgabe
wie im Original.

[Alle Änderungen am Quelltext ansehen](https://github.com/Maxlide/vice/compare/1795d399fb...work/3.11)

## Die Neuerungen nutzen

### CRT-Shader und Bilddrehung

In den Anzeige-Einstellungen als „GL render filter“ den Eintrag **CRT shader** wählen, oder beim
Start angeben:

```powershell
x64sc.exe -VICIIglfilter 3
```

Der Shader ist ab Werk ausgeschaltet und wirkt am besten in großen Fenstern. Das Bild dreht
**Rotate 90°** in denselben Einstellungen oder `-VICIIrotate`. Bei anderen Videochips steht `VDC`,
`VIC`, `TED` oder `Crtc` an der Stelle von `VICII`.

Bekannte Einschränkung: Bei gedrehtem oder gespiegeltem Bild stimmt die Position des Lichtgriffels
nicht.

### VICE durch KI bedienen lassen

Der MCP-Server startet Programme, tippt, liest den Bildschirm und hilft beim Debuggen. Einrichtung
und Werkzeuge beschreibt [vice-mcp/README.md](https://github.com/Maxlide/vice/blob/work/3.11/vice-mcp/README.md).

### Neue Befehle im Binärmonitor

| Befehl | Funktion |
|---|---|
| `0x53` | alle Einstellungen auflisten |
| `0x54`, `0x55` | Warp-Modus abfragen und setzen |
| `0x75` | eine feste Zahl Zyklen oder Bilder laufen lassen |
| `0x87` | Beschreibung des letzten Fehlers abrufen |
| `0xd1`, `0xd2` | Disketten-, Band- und Modul-Images einlegen und entfernen |
| `0xe1` | Textmonitor-Befehl ausführen und die Ausgabe erhalten |

Die Nummern sind vorläufig und können sich noch ändern. Details stehen im Handbuch
([vice.texi](https://github.com/Maxlide/vice/blob/work/3.11/vice/doc/vice.texi)).

Behoben sind außerdem ein möglicher Pufferüberlauf bei übergroßen Befehlen, Fehler bei der
CPU-History, der fehlende Programmzähler im JAM-Ereignis und das Setzen leerer Texteinstellungen.

## Bauen unter Windows

Fertige Programmpakete bietet dieser Fork nicht an. Zum Bauen wird
[MSYS2](https://www.msys2.org/) mit den UCRT64-Paketen aus
[build-main-on-push.yml](https://github.com/Maxlide/vice/blob/work/3.11/.github/workflows/build-main-on-push.yml) benötigt:

```powershell
git clone -b work/3.11 https://github.com/Maxlide/vice.git
```

```powershell
cd vice
```

```powershell
.\build-vice.ps1 -Msys C:\msys64 -Start
```

Das Ergebnis liegt in `build-ucrt64\vice\GTK3VICE-3.11-win64\bin`.

## Das Original

- [Webseite, Dokumentation und offizielle Downloads](https://vice-emu.sourceforge.io/)
- [Offizieller Git-Spiegel](https://github.com/VICE-Team/svn-mirror)

Fehler, die nur in diesem Fork auftreten, bitte nicht dem VICE-Team melden. VICE und dieser Fork
stehen unter der [GPL, Version 2 oder später](vice/COPYING).

# VICE-MCP

Ein kleiner MCP-Server, mit dem ein KI-Assistent wie Claude den Commodore-Emulator VICE
bedient: Programme starten, tippen, Bildschirm ansehen, Speicher lesen und ändern, debuggen.

Er braucht ein VICE vom Branch `feature/binmon-mcp`, weil er dessen neue Binärmonitor-Befehle
nutzt. Mit einem gewöhnlichen VICE 3.11 meldet er einen Fehler.

## Einrichten

Python ab 3.11, in diesem Ordner:

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```

In Claude Code anmelden:

```powershell
claude mcp add vice -- G:\Vice311Git\vice-mcp\.venv\Scripts\python.exe G:\Vice311Git\vice-mcp\server.py
```

VICE wird in `..\build-ucrt64\vice\GTK3VICE-3.11-win64\bin` gesucht. Einen anderen Ordner gibt
die Umgebungsvariable `VICE_BIN` an.

## So arbeitet er

- `vice_start` öffnet VICE in einem eigenen Fenster, mit eigener Konfiguration in `work\`.
  Deine VICE-Einstellungen bleiben unberührt.
- Zwischen zwei Aufrufen ist die Maschine angehalten. `run` lässt sie eine feste Zahl Bilder oder
  Zyklen laufen, `resume` ohne Ende, etwa damit du selbst spielen kannst. Auch `type_text`,
  `joystick`, `autostart` und `reset` lassen sie eine Weile laufen und halten sie danach an.
- Relative Pfade bei `save_snapshot` und `load_snapshot` beziehen sich auf `work\`.
- `vice_connect` verbindet sich mit einem VICE, das du selbst mit `-binarymonitor` gestartet hast.
  `vice_stop` trennt dort nur die Verbindung und löscht die Haltepunkte, die der Server gesetzt hat.
- Endet der Server, endet auch das von ihm gestartete VICE. Nicht Gespeichertes geht verloren.

| Bereich | Werkzeuge |
|---|---|
| Emulator | `vice_start` `vice_connect` `vice_stop` `status` |
| Ablauf | `run` `resume` `pause` `reset` `step` |
| Eingabe | `type_text` `joystick` |
| Bildschirm | `screenshot` `screen_text` |
| Medien | `autostart` `attach_image` `detach_image` `save_snapshot` `load_snapshot` |
| Speicher und CPU | `read_memory` `write_memory` `registers` `set_register` `disassemble` |
| Haltepunkte | `add_checkpoint` `delete_checkpoint` `list_checkpoints` |
| Sonstiges | `list_settings` `change_setting` `monitor_command` |

## Zu beachten

- Der Server darf mit deinen Rechten Dateien lesen und schreiben: Programme schreiben auf
  eingelegte Disketten-Images, `save_snapshot` und `monitor_command` legen Dateien an und
  überschreiben vorhandene. Von wichtigen Images eine Kopie verwenden.
- Der Binärmonitor hat kein Passwort. Er ist nur vom eigenen Rechner aus erreichbar.
- Der Musikspieler VSID wird nicht unterstützt.

## Tests

Sie starten alle neun Emulatoren nacheinander, mit sichtbaren Fenstern:

```powershell
.venv\Scripts\python -m unittest test_server
```

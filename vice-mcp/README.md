# VICE-MCP

A small MCP server that lets an AI assistant such as Claude operate the Commodore emulator VICE:
start programs, type, look at the screen, read and change memory, debug.

It needs the VICE from this fork (branch `work/3.11`), because it uses the binary monitor commands
added there. With the original VICE 3.11 it reports an error. The
[README of the fork](../README.md#building-on-windows) explains how to build it.

## Setup

Python 3.11 or later, in this folder:

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```

Register it in Claude Code for all projects, also in this folder:

```powershell
claude mcp add --scope user vice -- "$PWD\.venv\Scripts\python.exe" "$PWD\server.py"
```

VICE is expected in `..\build-ucrt64\vice\GTK3VICE-3.11-win64\bin`. Set the environment variable
`VICE_BIN` to use a different folder.

## How it works

- `vice_start` opens VICE in its own window, with its own configuration in `work\`.
  Your VICE settings are not touched.
- The machine is paused between two calls. `run` lets it run for a fixed number of frames or
  cycles, `resume` without an end, for example so that you can play yourself. `type_text`,
  `joystick`, `autostart` and `reset` also let it run for a while and pause it again afterwards.
- Relative paths given to `save_snapshot` and `load_snapshot` are based on `work\`.
- `vice_connect` connects to a VICE that you started yourself with `-binarymonitor`.
  In that case `vice_stop` only disconnects and deletes the checkpoints set by the server.
- When the server ends, the VICE it started ends too. Anything not saved is lost.

| Area | Tools |
|---|---|
| Emulator | `vice_start` `vice_connect` `vice_stop` `status` |
| Execution | `run` `resume` `pause` `reset` `step` |
| Input | `type_text` `joystick` |
| Screen | `screenshot` `screen_text` |
| Media | `autostart` `attach_image` `detach_image` `save_snapshot` `load_snapshot` |
| Memory and CPU | `read_memory` `write_memory` `registers` `set_register` `disassemble` |
| Checkpoints | `add_checkpoint` `delete_checkpoint` `list_checkpoints` |
| Other | `list_settings` `change_setting` `monitor_command` |

## Please note

- The server can read and write files with your permissions: programs write to attached disk
  images, and `save_snapshot` and `monitor_command` create files and overwrite existing ones.
  Use a copy of important images.
- The binary monitor has no password. It can only be reached from your own computer.
- The music player VSID is not supported.

## Tests

They start all nine emulators one after another, with visible windows:

```powershell
.venv\Scripts\python -m unittest test_server
```

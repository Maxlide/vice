# VICE 3.11 – Extended Fork

Unofficial fork of the Commodore emulator [VICE](https://vice-emu.sourceforge.io/), based on
**release 3.11**. Its main additions are a CRT shader for Windows and remote control by AI
assistants and other tools.

**[Download for Windows and Ubuntu 24.04](https://github.com/Maxlide/vice/releases)** (64 bit, GTK3).

- **Windows:** extract the ZIP file and start one of the emulators in the folder `bin`, for example
  `x64sc.exe`. The programs are not signed, so Windows may show a warning when you start them for
  the first time.
- **Ubuntu 24.04:** install the package with `sudo apt install ./VICE-*.deb` and start for example
  `x64sc`. This also works in WSL.

> The changes are in the branch [`work/3.11`](https://github.com/Maxlide/vice/tree/work/3.11).
> The code in the branch `main` is identical to the original.

## Differences from the original

| Area | Original VICE 3.11 | This fork |
|---|---|---|
| **CRT shader** (Windows, GTK3) | not available | scanlines, phosphor stripes and curvature, rendered by the GPU |
| **Rotate the picture** (Windows, GTK3) | option greyed out | 90° clockwise |
| **Video output** (Windows, GTK3) | DirectX 11, older blit model | DirectX 11 with the flip model, a prerequisite for variable refresh rates (VRR) |
| **Operation by AI** | not available | MCP server that lets Claude, for example, operate VICE |
| **Binary monitor** | command set of 3.11 | eight additional commands and several bug fixes |
| **Building on Windows** | manual steps | one script: `build-vice.ps1` |
| **Building on Linux and WSL** | manual steps | one script: `build-vice.sh` |

The emulation of the machines themselves is unchanged. The new graphics features are only available
in the GTK3 version on Windows. On Linux and macOS, and in the SDL version, the video output is the
same as in the original.

[View all source code changes](https://github.com/Maxlide/vice/compare/1795d399fb...work/3.11)

## Using the new features

### CRT shader and rotation

Select **CRT shader** under "GL render filter" in the display settings, or pass it on startup:

```powershell
x64sc.exe -VICIIglfilter 3
```

The shader is off by default and looks best in large windows. To rotate the picture, use
**Rotate 90°** in the same settings or `-VICIIrotate`. For other video chips, replace `VICII` with
`VDC`, `VIC`, `TED` or `Crtc`.

Known limitation: the light pen position is wrong when the picture is rotated or flipped.

### Letting an AI operate VICE

The MCP server starts programs, types, reads the screen and helps with debugging. Setup and tools
are described in [vice-mcp/README.md](https://github.com/Maxlide/vice/blob/work/3.11/vice-mcp/README.md).

### New binary monitor commands

| Command | Function |
|---|---|
| `0x53` | list all settings |
| `0x54`, `0x55` | get and set warp mode |
| `0x75` | run for a fixed number of cycles or frames |
| `0x87` | get a description of the last error |
| `0xd1`, `0xd2` | attach and detach disk, tape and cartridge images |
| `0xe1` | execute a text monitor command and return its output |

The command numbers are preliminary and may still change. See the manual
([vice.texi](https://github.com/Maxlide/vice/blob/work/3.11/vice/doc/vice.texi)) for details.

Also fixed: a possible buffer overflow with oversized commands, bugs in the CPU history, the missing
program counter in the JAM event, and setting string resources to an empty string.

## Building on Windows

Prebuilt packages are available under [Releases](https://github.com/Maxlide/vice/releases). To build
VICE yourself you need [MSYS2](https://www.msys2.org/) with the UCRT64 packages listed in
[build-main-on-push.yml](https://github.com/Maxlide/vice/blob/work/3.11/.github/workflows/build-main-on-push.yml):

```powershell
git clone -b work/3.11 https://github.com/Maxlide/vice.git
```

```powershell
cd vice
```

```powershell
.\build-vice.ps1 -Msys C:\msys64 -Start
```

The result is in `build-ucrt64\vice\GTK3VICE-3.11-win64\bin`.

## Building on Linux or WSL

`build-vice.sh` builds the GTK3 version. It was tested with Ubuntu 24.04 in WSL2 on Windows 11 and
names the packages that are still missing:

```bash
git clone -b work/3.11 https://github.com/Maxlide/vice.git
cd vice
bash build-vice.sh --start
```

In WSL, the script can also be run directly in a repository on a Windows drive. It builds in the
folder `~/vice-build`, the programs are in `~/vice-build/install/bin`. Run it with `--help` to see
all options.

## The original

- [Website, documentation and official downloads](https://vice-emu.sourceforge.io/)
- [Official Git mirror](https://github.com/VICE-Team/svn-mirror)

Please do not report bugs that only occur in this fork to the VICE team. VICE and this fork are
licensed under the [GPL, version 2 or later](vice/COPYING).

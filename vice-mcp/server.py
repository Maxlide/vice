"""MCP server that lets an AI assistant operate the Commodore emulator VICE."""

import functools
import struct
import threading
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError

from vice_client import Vice, ViceError

Machine = Literal["x64sc", "x128", "xvic", "xpet", "xplus4", "xcbm2", "xcbm5x0", "x64dtv", "xscpu64"]
Direction = Literal["up", "down", "left", "right", "fire"]

mcp = MCPServer("vice", instructions="""\
Operates VICE, an emulator of Commodore computers (C64, C128, VIC-20, PET, Plus/4, ...).
Begin with vice_start. The emulated machine is PAUSED between two calls: use run to let
time pass, for example to wait for a program. type_text, joystick, autostart and reset let
the machine run for a while themselves. 50 frames are one second (PAL).
Use screen_text to read text screens, and screenshot for graphics.
Addresses are strings in hexadecimal such as "0400" or "$0400".""")

vice = Vice()
lock = threading.Lock()


def tool(function):
    """Register a tool: one at a time, readable errors, and keep on running after resume."""
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with lock:
            try:
                stopped = vice.notice_stop()
                try:
                    result = function(*args, **kwargs)
                finally:
                    if vice.sock and vice.free_running and function.__name__ != "resume":
                        vice.resume()
                if stopped and isinstance(result, str):
                    result = f"Note: the machine had stopped, {stopped}.\n{result}"
                return result
            except (ViceError, OSError) as error:
                raise ToolError(str(error)) from error
            except struct.error as error:
                raise ToolError(f"A number is out of range: {error}") from error
    return mcp.tool(structured_output=False)(wrapper)


def number(text, what="address"):
    try:
        value = int(text.strip().lower().removeprefix("$").removeprefix("0x"), 16)
    except ValueError:
        raise ViceError(f"{text!r} is not a hexadecimal {what}") from None
    if what == "address" and value > 0xFFFF:
        hint = f" Decimal {text.strip()} is ${int(text):04x}." if text.strip().isdecimal() and int(text) <= 0xFFFF else ""
        raise ViceError(f"The address {text!r} is beyond $ffff, addresses are hexadecimal.{hint}")
    return value


@tool
def vice_start(machine: Machine = "x64sc", sound: bool = False) -> str:
    """Start an emulator in its own window and wait until it has booted. x64sc is the C64,
    x128 the C128, xvic the VIC-20, xpet the PET, xplus4 the Plus/4, xcbm2 and xcbm5x0 the
    CBM-II models, x64dtv the C64DTV, xscpu64 a C64 with SuperCPU."""
    vice.start(machine, sound)
    vice.boot()
    return f"{machine} is running and paused.\n{vice.screen_text()}"


@tool
def vice_connect(port: int = 6502) -> str:
    """Connect to a VICE that the user has started with the option -binarymonitor."""
    vice.connect(port)
    return "Connected, the machine is paused now."


@tool
def vice_stop() -> str:
    """Quit the emulator, anything not saved is lost. One that was not started by vice_start runs on:
    this only disconnects from it and deletes the checkpoints that add_checkpoint has set there."""
    return vice.close()


@tool
def status() -> str:
    """Tell which machine is running and what it is doing."""
    if not vice.sock:
        return "VICE is not running."
    registers = vice.registers()
    return (f"{vice.machine}, {'running' if vice.free_running else 'paused'}, "
            f"PC=${registers['PC'][0]:04x}")


@tool
def run(frames: int = 50, cycles: int = 0, warp: bool = True) -> str:
    """Let the machine run for a number of frames (or CPU cycles if given), then pause again.
    Ends early at a checkpoint. warp runs as fast as possible; turn it off if the user
    wants to watch or listen."""
    return vice.run(cycles, False, warp) if cycles else vice.run(frames, True, warp)


@tool
def resume() -> str:
    """Let the machine run on without an end, so that the user can use it. It keeps running
    while other tools only look or change something. run, step, pause, type_text, joystick,
    autostart and reset leave it paused again."""
    vice.resume()
    return "Running."


@tool
def pause() -> str:
    """Pause the machine after resume."""
    vice.pause()
    return "Paused."


@tool
def reset(hard: bool = False) -> str:
    """Reset the machine and wait until it has booted. hard also clears the memory."""
    return vice.reset(hard)


@tool
def type_text(text: str) -> str:
    """Type on the keyboard. A line feed is the RETURN key. Lower case letters are the
    unshifted keys, so BASIC has to be written in lower case.
    The machine runs until it has read the text and a little longer (about 3 frames per
    character), then it is paused. Returns the text screen, so screen_text is not needed after it."""
    result = vice.type_text(text)
    return f"{result}\n{vice.screen_text()}"


@tool
def joystick(directions: list[Direction], port: Literal[1, 2] = 2, frames: int = 10) -> str:
    """Hold a joystick in the given directions while the machine runs for a number of frames
    in normal speed, then let go. Most C64 games use port 2."""
    if not 1 <= frames <= 3000:
        raise ViceError("Hold it between 1 and 3000 frames")
    bits = sum({"up": 1, "down": 2, "left": 4, "right": 8, "fire": 16}[d] for d in set(directions))
    vice.joystick(port, bits, 0)
    try:
        return vice.run(frames, warp=False)
    finally:
        if vice.sock:
            vice.joystick(port, 0, 0)


@tool
def screenshot(vdc: bool = False) -> Image:
    """Picture of the current screen. vdc: the 80 column screen of the C128. After a stop in the
    middle of a frame, for example at a checkpoint or after step, only the upper part is new and
    the rest still shows the previous frame. run with frames=1 completes it."""
    return Image(data=vice.screenshot(vdc), format="png")


@tool
def screen_text() -> str:
    """Content of the text screen without blank lines, with the address of each line where there is
    room for it. Colours and reversed blanks are not visible in it, and while graphics are shown
    there is only a note: use screenshot then."""
    return vice.screen_text()


@tool
def autostart(path: str, run_program: bool = True, file_index: int = 0, frames: int = 500) -> str:
    """Load a program or a disk, tape or cartridge image, start it, and run for a number of frames.
    This resets the machine. file_index selects a file of a disk image: 1 is the first in
    the directory, 2 the second and so on. 0 loads "*", which is normally the first one, too."""
    vice.autostart(path, run_program, file_index)
    return f"{vice.run(frames)}\n{vice.screen_text()}"


@tool
def attach_image(path: str, unit: int = 8, drive: Literal[0, 1] = 0) -> str:
    """Insert a disk (unit 8 to 11), tape (unit 1) or cartridge (unit 32) image without starting it.
    Programs may write to the image. A cartridge resets the machine at the next run."""
    vice.attach(path, unit, drive)
    if vice.drive_is_off(unit):
        kind = vice.get_setting("Drive8Type") or 1541
        return (f"Attached, but drive {unit} is switched off and programs cannot use it. "
                f"Switch it on with change_setting, name Drive{unit}Type, value {kind}, and then attach the image again.")
    return "Attached."


@tool
def detach_image(unit: int = 8, drive: Literal[0, 1] = 0) -> str:
    """Remove a disk, tape or cartridge image."""
    vice.detach(unit, drive)
    return "Detached."


@tool
def read_memory(start: str, length: int = 256, bank: str = "", device: int = 0) -> str:
    """Hex dump of the memory. bank is for example ram, rom, io or cpu (default: what the CPU
    sees). device 8 to 11 reads the memory of a disk drive."""
    if length > 8192:
        raise ViceError("At most 8192 bytes at once")
    first = number(start)
    data = vice.read(first, length, bank, device)
    lines = []
    for pos in range(0, len(data), 16):
        part = data[pos:pos + 16]
        text = "".join(chr(c) if 32 <= c < 127 else "." for c in part)
        lines.append(f"{first + pos:04x}  {part.hex(' '):<47}  {text}")
    return "\n".join(lines)


@tool
def write_memory(start: str, data: str, bank: str = "", device: int = 0) -> str:
    """Write bytes to the memory, given in hexadecimal such as "a9 00 8d 20 d0"."""
    try:
        raw = bytes.fromhex(data)
    except ValueError:
        raise ViceError("data must consist of hexadecimal bytes") from None
    vice.write(number(start), raw, bank, device)
    return f"{len(raw)} bytes written."


@tool
def registers(device: int = 0) -> str:
    """Registers of the CPU, or of the CPU in disk drive 8 to 11."""
    return " ".join(f"{name}={value:0{(bits + 3) // 4}x}" for name, (value, bits) in vice.registers(device).items())


@tool
def set_register(name: str, value: str, device: int = 0) -> str:
    """Set a CPU register to a hexadecimal value. Set PC to continue somewhere else."""
    vice.set_register(name, number(value, "value"), device)
    return "Set."


@tool
def step(count: int = 1, over_subroutines: bool = False) -> str:
    """Execute single instructions, and show where the CPU is then."""
    if not 1 <= count <= 65535:
        raise ViceError("count must be between 1 and 65535")
    vice.step(count, over_subroutines)
    pc = vice.registers()["PC"][0]
    return f"{vice.monitor('r')[1]}\n{vice.monitor(f'd {pc:04x} {pc:04x}')[1]}"


@tool
def disassemble(start: str, end: str) -> str:
    """Disassemble the memory from start to end."""
    first, last = number(start), number(end)
    if not first <= last <= min(0xFFFF, first + 4096):
        raise ViceError("The range must be valid and at most 4096 bytes long")
    return vice.monitor(f"d {first:04x} {last:04x}")[1]


@tool
def add_checkpoint(start: str, end: str = "", on_exec: bool = True, on_load: bool = False, on_store: bool = False,
                   condition: str = "", device: int = 0) -> str:
    """Stop the machine when an address (range) is executed, read or written. Use run afterwards.
    Optional condition in the syntax of the VICE monitor, such as "A == $05".
    Returns the number of the checkpoint. Numbers of deleted checkpoints are used again."""
    first = number(start)
    index = vice.add_checkpoint(first, number(end) if end else first, on_exec, on_load, on_store, condition, device)
    return f"Checkpoint {index}."


@tool
def delete_checkpoint(checkpoint: int) -> str:
    """Delete a checkpoint by the number that add_checkpoint returned or list_checkpoints shows, and
    tell which one it was. The number may be given to the next new checkpoint."""
    description = vice.describe_checkpoint(checkpoint)
    vice.delete_checkpoint(checkpoint)
    return f"Deleted checkpoint {checkpoint}: {description}."


@tool
def list_checkpoints() -> str:
    """List all checkpoints."""
    return vice.monitor("bk")[1]


@tool
def save_snapshot(path: str) -> str:
    """Save the state of the whole machine to a file, an existing file is overwritten.
    A relative path is based on the folder work of this server."""
    return f"Saved to {vice.save_snapshot(path)}."


@tool
def load_snapshot(path: str) -> str:
    """Restore the state of the machine from a file made by save_snapshot on the same machine type.
    A relative path is based on the folder work of this server."""
    vice.load_snapshot(path)
    return "Restored."


@tool
def list_settings(contains: str) -> str:
    """Find settings ("resources") of VICE by a part of their name, with their values."""
    found = [name for name in sorted(vice.setting_types()) if contains.lower() in name.lower()]
    return "\n".join(f"{name}={vice.get_setting(name)!r}" for name in found[:100]) or "None found."


@tool
def change_setting(name: str, value: str) -> str:
    """Change a setting of VICE until it quits. Some settings reset the machine."""
    kind = vice.setting_types().get(name)
    if kind is None:
        raise ViceError(f"Unknown setting {name!r}, look for it with list_settings")
    try:
        vice.set_setting(name, kind(value))
    except ValueError:
        raise ViceError(f"{name} needs a whole number") from None
    return f"{name}={vice.get_setting(name)!r}"


@tool
def monitor_command(command: str) -> str:
    """Execute a line in VICE's text monitor, for everything the other tools don't offer, such as
    "io d000", "chis 20" (last instructions), "bt" (stack) or "help". Don't resume the machine
    this way, use run."""
    failed, output = vice.monitor(command)
    if failed:
        raise ViceError(output)
    return output or "(no output)"


if __name__ == "__main__":
    try:
        mcp.run()
    finally:
        vice.close()

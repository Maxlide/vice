"""Client for VICE's binary monitor, including the commands added by this fork (branch work/3.11).

The emulation is stopped whenever a command is processed and stays stopped until it is
told to continue. This client keeps it that way, so nothing happens between two calls
unless resume() was used.
"""

import atexit
import os
import re
import socket
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = HERE / "work"
DEFAULT_BIN = HERE.parent / "build-ucrt64/vice/GTK3VICE-3.11-win64/bin"
MACHINES = ("x64sc", "x128", "xvic", "xpet", "xplus4", "xcbm2", "xcbm5x0", "x64dtv", "xscpu64")
# Files with these names have to be valid images. VICE would autostart anything else as a program.
DISK_SUFFIXES = {".d64", ".d67", ".d71", ".d80", ".d81", ".d82", ".g64", ".g71", ".p64", ".x64", ".d1m", ".d2m", ".d4m"}
TAPE_SUFFIXES = {".t64", ".tap"}
# Where the video chip tells with bit 5 that it shows a bitmap, as (bank, address)
BITMAP_FLAG = {"x64sc": ("io", 0xD011), "x128": ("io", 0xD011), "x64dtv": ("io", 0xD011), "xscpu64": ("io", 0xD011),
               "xcbm5x0": ("io", 0xD811), "xplus4": ("", 0xFF06)}
EVENT_ID = 0xFFFFFFFF
FILE_ENCODING = "mbcs" if sys.platform == "win32" else "utf-8"  # VICE opens files with fopen()

MEM_GET, MEM_SET, CHECKPOINT_SET, CHECKPOINT_DELETE = 0x01, 0x02, 0x12, 0x13
CHECKPOINT_INFO, CONDITION_SET, REGISTERS_GET, REGISTERS_SET = 0x11, 0x22, 0x31, 0x32
DUMP, UNDUMP, RESOURCE_GET, RESOURCE_SET, RESOURCE_LIST = 0x41, 0x42, 0x51, 0x52, 0x53
WARP_GET, WARP_SET, JAM, STOPPED, RUN_FINISHED = 0x54, 0x55, 0x61, 0x62, 0x64
STEP, KEYBOARD_FEED, RUN_FOR, PING, BANKS, REGISTER_NAMES = 0x71, 0x72, 0x75, 0x81, 0x82, 0x83
DISPLAY_GET, LAST_ERROR, PALETTE_GET, JOYSTICK_SET = 0x84, 0x87, 0x91, 0xA3
EXIT, QUIT, RESET, ATTACH, DETACH, AUTOSTART, MONITOR_COMMAND = 0xAA, 0xBB, 0xCC, 0xD1, 0xD2, 0xDD, 0xE1


class ViceError(Exception):
    """An expected failure, the text is meant for the user of the tool."""


def ascii_to_petscii(text):
    out = bytearray()
    for char in text.replace("\r\n", "\n"):
        code = ord(char)
        if char == "\n":
            out.append(0x0D)
        elif "a" <= char <= "z":
            out.append(code - 0x20)
        elif "A" <= char <= "Z":
            out.append(code + 0x80)
        elif 0x20 <= code <= 0x40 or char in "[]":
            out.append(code)
        elif char in "£↑←":
            out.append({"£": 0x5C, "↑": 0x5E, "←": 0x5F}[char])
        elif char == "^":
            out.append(0x5E)
        else:
            raise ViceError(f"The character {char!r} is not on a Commodore keyboard")
    return bytes(out)


def _kill_with_us(process):
    """Windows: tie the emulator to this process, so it ends even if we are killed."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class Limits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("sizes", ctypes.c_size_t * 2),
                    ("active", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("prio", wintypes.DWORD * 2),
                    ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    kernel.AssignProcessToJobObject(job, int(process._handle))
    return job  # stays open until this process ends


class Vice:
    def __init__(self):
        self.sock = None
        self.process = None
        self.machine = None
        self.free_running = False
        self.events = []
        self.checkpoints = {}  # the ones we have set, number: description
        self._buffer = b""
        self._request_id = 0
        self._job = None
        atexit.register(self.close)

    # --- connection -------------------------------------------------------

    def start(self, machine="x64sc", sound=False):
        if self.sock:
            raise ViceError("VICE is running already, stop it first")
        if machine not in MACHINES:
            raise ViceError(f"Unknown machine {machine!r}, possible: {', '.join(MACHINES)}")
        directory = Path(os.environ.get("VICE_BIN", DEFAULT_BIN))
        program = directory / (machine + (".exe" if sys.platform == "win32" else ""))
        if not program.is_file():
            raise ViceError(f"{program} does not exist. Build VICE first or set VICE_BIN.")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        WORK.mkdir(exist_ok=True)
        # own configuration file: the settings of the user stay untouched
        args = [str(program), "-config", str(WORK / f"{machine}.ini"), "-default", "-jamaction", "0",
                "-binarymonitor", "-binarymonitoraddress", f"ip4://127.0.0.1:{port}"]
        if not sound:
            args += ["-sounddev", "dummy"]
        with open(WORK / f"{machine}.log", "wb") as log:
            self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=WORK)
        self._job = _kill_with_us(self.process)
        try:
            self.connect(port, 30)
        except BaseException:
            self.close()
            raise
        self.machine = machine

    def connect(self, port, wait=3):
        if self.sock:
            raise ViceError("Connected already, stop first")
        end = time.monotonic() + wait
        while True:
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), 1)
                break
            except OSError:
                if self.process and self.process.poll() is not None:
                    raise ViceError(f"VICE ended while starting, see {WORK}") from None
                if time.monotonic() > end:
                    raise ViceError(f"No VICE binary monitor on port {port}") from None
                time.sleep(0.1)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._buffer = b""
        self.events = []
        self.free_running = False
        self.machine = f"port {port}"
        try:
            self.command(WARP_GET)
        except ViceError:
            self.close()
            raise ViceError("This VICE lacks the commands added by the fork this server belongs to. Build its branch work/3.11") from None

    def close(self):
        """Quit a VICE we started, only disconnect from any other. Tells what was done."""
        if not self.sock and not self.process:
            return "VICE was not running."
        result = "VICE has quit."
        if self.sock and not self.process:
            result = "Disconnected, VICE runs on."
            removed = self._remove_checkpoints()
            if removed:
                result += f" Checkpoints deleted there: {', '.join(removed)}."
        try:
            if self.sock:
                self.command(QUIT if self.process else EXIT, timeout=3)
        except (ViceError, OSError):
            pass
        if self.sock:
            self.sock.close()
        if self.process:
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.sock = self.process = self.machine = None
        self.free_running = False
        self.checkpoints = {}
        return result

    def _remove_checkpoints(self):
        """Delete our checkpoints, they would stop the VICE of the user later on."""
        removed = []
        try:
            self.command(PING, timeout=3)
            for number, description in self.checkpoints.items():
                try:
                    # the number may belong to a checkpoint of the user by now
                    if self.describe_checkpoint(number) == description:
                        self.command(CHECKPOINT_DELETE, struct.pack("<I", number))
                        removed.append(description)
                except ViceError:
                    if not self.sock:
                        break
        except ViceError:
            pass
        return removed

    # --- protocol ---------------------------------------------------------

    def _lost(self):
        if self.sock:
            self.sock.close()
        self.sock = None
        self.close()
        raise ViceError("The connection to VICE is lost, probably it was closed or it crashed")

    def _packet(self, timeout):
        """Next packet as (type, error, request id, body), None after the timeout."""
        end = time.monotonic() + timeout
        while True:
            if len(self._buffer) >= 12:
                length, = struct.unpack_from("<I", self._buffer, 2)
                if len(self._buffer) >= 12 + length:
                    kind, error, request = struct.unpack_from("<BBI", self._buffer, 6)
                    body = self._buffer[12:12 + length]
                    self._buffer = self._buffer[12 + length:]
                    return kind, error, request, body
            # an incomplete packet stays in the buffer
            self.sock.settimeout(max(0.001, end - time.monotonic()))
            try:
                data = self.sock.recv(1 << 18)
            except TimeoutError:
                return None
            except OSError:
                self._lost()
            if not data:
                self._lost()
            self._buffer += data

    def _raw_command(self, kind, body=b"", timeout=10.0):
        if not self.sock:
            raise ViceError("VICE is not running, use vice_start")
        self._request_id += 1
        try:
            self.sock.sendall(struct.pack("<BBIIB", 2, 2, len(body), self._request_id, kind) + body)
        except OSError:
            self._lost()
        end = time.monotonic() + timeout
        while True:
            packet = self._packet(end - time.monotonic())
            if packet is None:
                raise ViceError("VICE does not answer. Is it paused or is a dialog open in its window?")
            if packet[2] == self._request_id:
                return packet
            if packet[2] == EVENT_ID:
                self.events.append(packet)

    def command(self, kind, body=b"", timeout=10.0):
        _, error, _, answer = self._raw_command(kind, body, timeout)
        if error:
            _, failed, _, info = self._raw_command(LAST_ERROR)
            text = info[4:].decode("latin-1").strip() if not failed else ""
            raise ViceError(text or f"VICE reports error 0x{error:02x}")
        return answer

    def _wait_stopped(self, timeout):
        """Collect events until the monitor is open. Returns False after the timeout."""
        end = time.monotonic() + timeout
        while not any(event[0] == STOPPED for event in self.events):
            packet = self._packet(end - time.monotonic())
            if packet is None:
                return False
            if packet[2] == EVENT_ID:
                self.events.append(packet)
        return True

    # --- running ----------------------------------------------------------

    def notice_stop(self):
        """After resume(): find out whether a checkpoint or a JAM stopped the machine since."""
        if not self.sock or not self.free_running:
            return None
        while (packet := self._packet(0)) is not None:
            self.events.append(packet)
        if any(event[0] == STOPPED for event in self.events):
            self.free_running = False
            return self._stop_reason()
        return None

    def _stop_reason(self):
        for kind, _, _, body in self.events:
            if kind == JAM:
                return "the CPU executed a JAM opcode"
            if kind == CHECKPOINT_INFO and body[4]:
                return f"checkpoint {struct.unpack_from('<I', body)[0]} was hit"
        return "the monitor was opened"

    def resume(self):
        self.command(PING)  # reports that the machine stopped, which must not count below
        self.events = []
        self.command(EXIT)
        self.free_running = True

    def pause(self):
        self.command(PING)
        self.free_running = False

    def _run_once(self, unit, count, timeout):
        self.command(PING)  # stop first, so that the events below belong to this run
        self.events = []
        self.command(RUN_FOR, struct.pack("<BI", unit, count))
        if not self._wait_stopped(timeout):
            self.command(PING)
            raise ViceError("The run took too long and was stopped")
        finished = next((event[3] for event in self.events if event[0] == RUN_FINISHED), None)
        if finished is None:
            raise ViceError("VICE did not report the end of the run")
        result, resets, _, cycles = struct.unpack("<BBIQ", finished)
        return result == 0, resets, cycles

    def run(self, count, frames=True, warp=True):
        """Run for a number of frames or cycles. Returns a description of what happened."""
        in_frames = count if frames else count / 20000
        limit = 30000 if warp else 3000
        if count < 1 or in_frames > limit:
            raise ViceError(f"Run between 1 and {limit if frames else limit * 20000} {'frames' if frames else 'cycles'}")
        self.free_running = False
        timeout = in_frames / 25 + 20
        unit = 1 if frames else 0
        # Most frames are not drawn in warp mode. The last ones run at normal speed so
        # that a screenshot shows the current picture.
        tail = min(count, 3 if frames else 60000)
        done, resets, cycles, total = True, 0, 0, 0
        warped = count - tail if warp else 0
        if warped:
            before = self.command(WARP_GET)
            self.command(WARP_SET, b"\1")
            try:
                done, resets, cycles = self._run_once(unit, warped, timeout)
            finally:
                if self.sock:
                    self.command(WARP_SET, before)
            total = cycles
        if done:
            rest = count - warped if frames else count - total
            if rest > 0:
                done, more, cycles = self._run_once(unit, rest, timeout)
                resets += more
                total = cycles if more else total + cycles
        text = f"Completed, {total} cycles." if done else f"Stopped early after {total} cycles: {self._stop_reason()}."
        if resets:
            text += " The machine was reset; the run and the cycles count from the reset."
        return text

    def boot(self):
        """Run until BASIC is ready, or until it is clear that something else was started."""
        # Longer than any machine shows the screen from before a reset, and longer than VICE
        # holds back typed text after a reset (up to 8 seconds, on xcbm5x0).
        result = self.run(500)
        for _ in range(10):
            if result.startswith("Stopped"):
                return result
            if "READY" in self.monitor("sc")[1].upper():
                return "Ready."
            result = self.run(50)
        return "Running, but no BASIC prompt appeared."

    def step(self, count=1, over=False):
        self.free_running = False
        self.command(PING)
        self.events = []
        self.command(STEP, struct.pack("<BH", over, count))
        if not self._wait_stopped(20):
            self.command(PING)
            raise ViceError("The instructions did not finish within 20 seconds")

    # --- machine ----------------------------------------------------------

    def monitor(self, line):
        data = line.encode("latin-1", "replace")
        answer = self.command(MONITOR_COMMAND, struct.pack("<H", len(data)) + data)
        return bool(answer[0]), answer[5:].decode("latin-1").rstrip()

    def screen_text(self):
        """The text screen without blank lines, or a note if a bitmap is shown instead."""
        header, *lines = self.monitor("sc")[1].split("\n")
        # the 80 column screen of the C128 has its own chip
        if self.machine in BITMAP_FLAG and "Displaying 40x" in header:
            bank, address = BITMAP_FLAG[self.machine]
            if self.read(address, 1, bank)[0] & 0x20:
                return "The machine shows graphics, use screenshot to see them."
        lines = [line.rstrip() for line in lines if re.sub(r"^\*C:[0-9a-f]{4}", "", line).strip()]
        if not lines:
            return f"{header}\n(only blank lines)"
        return "\n".join([header.rstrip(":") + ", without blank lines:", *lines])

    def _bank(self, name):
        if not name:
            return 0
        data = self.command(BANKS)
        banks, pos = {}, 2
        while pos < len(data):
            size, number, length = struct.unpack_from("<BHB", data, pos)
            banks[data[pos + 4:pos + 4 + length].decode()] = number
            pos += size + 1
        if name not in banks:
            raise ViceError(f"Unknown bank {name!r}, possible: {', '.join(banks)}")
        return banks[name]

    @staticmethod
    def _space(device):
        if device not in (0, 8, 9, 10, 11):
            raise ViceError("Device must be 0 (computer) or 8 to 11 (disk drive)")
        return device - 7 if device else 0

    def read(self, start, length, bank="", device=0):
        if not (0 <= start <= 0xFFFF and 1 <= length <= 0x10000 - start):
            raise ViceError("The range must lie within $0000 to $ffff")
        body = struct.pack("<BHHBH", 0, start, start + length - 1, self._space(device), self._bank(bank))
        return self.command(MEM_GET, body)[2:]

    def write(self, start, data, bank="", device=0):
        if not (data and 0 <= start and start + len(data) <= 0x10000):
            raise ViceError("The range must lie within $0000 to $ffff and must not be empty")
        body = struct.pack("<BHHBH", 0, start, start + len(data) - 1, self._space(device), self._bank(bank))
        self.command(MEM_SET, body + data)

    def _register_info(self, space):
        data = self.command(REGISTER_NAMES, bytes([space]))
        info, pos = {}, 2
        while pos < len(data):
            size, number, bits, length = data[pos:pos + 4]
            info[data[pos + 4:pos + 4 + length].decode()] = (number, bits)
            pos += size + 1
        return info

    def registers(self, device=0):
        space = self._space(device)
        names = {number: (name, bits) for name, (number, bits) in self._register_info(space).items()}
        data = self.command(REGISTERS_GET, bytes([space]))
        result, pos = {}, 2
        while pos < len(data):
            size, number, value = struct.unpack_from("<BBH", data, pos)
            name, bits = names[number]
            result[name] = (value, bits)
            pos += size + 1
        return result

    def set_register(self, name, value, device=0):
        space = self._space(device)
        info = self._register_info(space)
        match = next((n for n in info if n.upper() == name.upper()), None)
        if match is None:
            raise ViceError(f"Unknown register {name!r}, possible: {', '.join(info)}")
        number, bits = info[match]
        if not 0 <= value < 1 << bits:
            raise ViceError(f"{match} has only {bits} bits")
        self.command(REGISTERS_SET, struct.pack("<BHBBH", space, 1, 3, number, value))

    def add_checkpoint(self, start, end, on_exec, on_load, on_store, condition="", device=0):
        operation = on_load | on_store << 1 | on_exec << 2
        if not operation:
            raise ViceError("Choose at least one of exec, load and store")
        if not 0 <= start <= end <= 0xFFFF:
            raise ViceError("The range must lie within $0000 to $ffff")
        body = struct.pack("<HHBBBBB", start, end, 1, 1, operation, 0, self._space(device))
        number, = struct.unpack_from("<I", self.command(CHECKPOINT_SET, body))
        if condition:
            text = condition.encode("latin-1", "replace")[:255]
            try:
                self.command(CONDITION_SET, struct.pack("<IB", number, len(text)) + text)
            except ViceError as error:
                self.delete_checkpoint(number)
                raise ViceError(f"{error}\nThe condition must look like A == $05, with == to compare.") from None
        self.checkpoints[number] = self.describe_checkpoint(number)
        return number

    def describe_checkpoint(self, number):
        body = self.command(CHECKPOINT_INFO, struct.pack("<I", number))
        start, end = struct.unpack_from("<HH", body, 5)
        kinds = [name for bit, name in ((4, "exec"), (1, "load"), (2, "store")) if body[11] & bit]
        device = f" of drive {body[22] + 7}" if body[22] else ""
        return f"{'/'.join(kinds)} ${start:04x}" + (f"-${end:04x}" if end != start else "") + device

    def delete_checkpoint(self, number):
        self.command(CHECKPOINT_DELETE, struct.pack("<I", number))
        self.checkpoints.pop(number, None)

    def reset(self, hard=False):
        """Reset and wait until BASIC is ready."""
        self.command(RESET, bytes([hard]))
        return self.boot()

    def type_text(self, text):
        """Type a text, and let the machine run until it has read it."""
        data = ascii_to_petscii(text)
        for pos in range(0, len(data), 200):
            part = data[pos:pos + 200]
            self.command(KEYBOARD_FEED, bytes([len(part)]) + part)
            result = self.run(30 + 3 * len(part))
            if result.startswith("Stopped"):
                return result
        return "Typed."

    def joystick(self, port, bits, frames):
        self.command(JOYSTICK_SET, struct.pack("<BHH", port, bits, frames))

    # --- media, snapshots, settings ----------------------------------------

    @staticmethod
    def _filename(path, must_exist=True):
        path = Path(path).expanduser().resolve()
        if must_exist and not path.is_file():
            raise ViceError(f"{path} does not exist")
        try:
            return str(path).encode(FILE_ENCODING)
        except UnicodeEncodeError:
            raise ViceError(f"VICE cannot open {path}, the name has characters outside the Windows code page") from None

    def attach(self, path, unit=8, drive=0):
        name = self._filename(path)
        try:
            self.command(ATTACH, struct.pack("<BBH", unit, drive, len(name)) + name)
        except ViceError as error:
            if 8 <= unit <= 11 and self.sock:
                raise ViceError(f"{error}. An image can only be in one drive at a time.") from None
            raise

    def drive_is_off(self, unit):
        # with a trap device VICE serves the KERNAL itself, without an emulated drive
        return (8 <= unit <= 11 and self.get_setting(f"Drive{unit}Type") == 0
                and self.get_setting(f"TrapDevice{unit}") == 0)

    def detach(self, unit=8, drive=0):
        self.command(DETACH, bytes([unit, drive]))

    def _short(self, name):
        if len(name) > 254:
            raise ViceError("The path is too long for VICE")
        return bytes([len(name)]) + name

    def _check_image(self, path):
        """Refuse a file that is named like an image but isn't one."""
        suffix = Path(path).suffix.lower()
        if suffix in DISK_SUFFIXES or suffix in TAPE_SUFFIXES:
            # autostart attaches it to this unit anyway
            self.attach(path, 8 if suffix in DISK_SUFFIXES else 1)
        elif suffix == ".crt":
            with open(Path(path).expanduser(), "rb") as file:
                if b"CARTRIDGE" not in file.read(16):
                    raise ViceError(f"{path} is not a cartridge image")

    def autostart(self, path, run=True, index=0):
        if not 0 <= index <= 0xFFFF:
            raise ViceError("file_index must not be negative or above 65535")
        body = struct.pack("<BH", run, index) + self._short(self._filename(path))
        self._check_image(path)
        # When it has started the program, VICE restores the warp mode of this moment. That
        # happens in the middle of a run, so it has to be on or the rest would be slow.
        before = self.command(WARP_GET)
        self.command(WARP_SET, b"\1")
        try:
            self.command(AUTOSTART, body)
        except ViceError as error:
            if index and self.sock and Path(path).suffix.lower() in DISK_SUFFIXES:
                raise ViceError(f"VICE cannot start file {index} of this disk ({error}). Files count from 1. "
                                f"The disk contains:\n{self.monitor('list')[1]}") from None
            raise ViceError(f"VICE cannot start {path} ({error})") from None
        finally:
            if self.sock:
                self.command(WARP_SET, before)

    def save_snapshot(self, path):
        path = WORK / Path(path).expanduser()
        self.command(DUMP, b"\0\0" + self._short(self._filename(path, False)), 30)
        return path

    def load_snapshot(self, path):
        path = WORK / Path(path).expanduser()
        name = self._short(self._filename(path))
        try:
            self.command(UNDUMP, name, 30)
        except ViceError as error:
            # VICE does not tell the reason, but the file begins with the name of its machine
            with open(path, "rb") as file:
                head = file.read(37)
            if not head.startswith(b"VICE Snapshot File\x1a"):
                raise ViceError(f"{path} is not a VICE snapshot") from None
            made_on = head[21:37].rstrip(b"\0").decode("latin-1")
            raise ViceError(f"VICE cannot load {path} ({error}). It was saved on the machine {made_on}, now running: "
                            f"{self.machine}. A snapshot needs the same machine and VICE version.") from None

    def setting_types(self):
        data = self.command(RESOURCE_LIST)
        result, pos = {}, 2
        while pos < len(data):
            size, kind, length = data[pos:pos + 3]
            result[data[pos + 3:pos + 3 + length].decode()] = int if kind else str
            pos += size + 1
        return result

    def get_setting(self, name):
        data = self.command(RESOURCE_GET, self._short(name.encode()))
        if data[0]:
            return int.from_bytes(data[2:2 + data[1]], "little", signed=True)
        return data[2:2 + data[1]].decode(FILE_ENCODING, "replace")

    def set_setting(self, name, value):
        kind = 1 if isinstance(value, int) else 0
        raw = struct.pack("<i", value) if kind else value.encode(FILE_ENCODING, "replace")
        self.command(RESOURCE_SET, bytes([kind]) + self._short(name.encode()) + self._short(raw))

    # --- picture ----------------------------------------------------------

    def screenshot(self, vdc=False, scale=2, border=24):
        """The current picture as PNG."""
        data = self.command(DISPLAY_GET, bytes([not vdc, 0]))
        info, = struct.unpack_from("<I", data)
        width, height, left, top, inner_w, inner_h = struct.unpack_from("<6H", data, 4)
        pixels = data[4 + info + 4:]
        colours = self.command(PALETTE_GET, bytes([not vdc]))
        palette, pos = b"", 2
        while pos < len(colours):
            palette += colours[pos + 1:pos + 4]
            pos += colours[pos] + 1
        x0, x1 = max(0, left - border), min(width, left + inner_w + border)
        y0, y1 = max(0, top - border), min(height, top + inner_h + border)
        rows = bytearray()
        for y in range(y0, y1):
            line = pixels[y * width + x0:y * width + x1]
            wide = bytearray(len(line) * scale)
            for i in range(scale):
                wide[i::scale] = line
            rows += (b"\0" + wide) * scale

        def chunk(name, content):
            return struct.pack(">I", len(content)) + name + content + struct.pack(">I", zlib.crc32(name + content))

        header = struct.pack(">IIBBBBB", (x1 - x0) * scale, (y1 - y0) * scale, 8, 3, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"PLTE", palette)
                + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))

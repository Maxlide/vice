"""Tests the server the way an MCP client uses it, with the real VICE.

    .venv/Scripts/python -m unittest -v test_server
"""

import asyncio
import base64
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import Client, StdioServerParameters

import vice_client

HERE = Path(__file__).resolve().parent
SERVER = StdioServerParameters(command=sys.executable, args=[str(HERE / "server.py")],
                               env={k: v for k, v in os.environ.items() if k in ("VICE_BIN", "SYSTEMROOT", "PATH")})
BIN = Path(os.environ.get("VICE_BIN", vice_client.DEFAULT_BIN))


class Session:
    """Calls tools like client.call_tool, but returns the text and raises on errors."""

    async def __aenter__(self):
        self.client = Client(SERVER)
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *info):
        try:
            await self.client.call_tool("vice_stop", {})
        finally:
            await self.client.__aexit__(*info)

    async def raw(self, name, /, **arguments):
        return await self.client.call_tool(name, arguments)

    async def ok(self, name, /, **arguments):
        result = await self.raw(name, **arguments)
        text = result.content[0].text if result.content[0].type == "text" else result.content[0]
        if result.is_error:
            raise AssertionError(f"{name}: {text}")
        return text

    async def fails(self, name, /, **arguments):
        result = await self.raw(name, **arguments)
        if not result.is_error:
            raise AssertionError(f"{name} should have failed: {result.content}")
        return result.content[0].text


class C64(unittest.IsolatedAsyncioTestCase):
    async def test_basic_and_memory(self):
        async with Session() as s:
            self.assertIn("vice_start", await s.fails("run"))
            self.assertIn("READY", (await s.ok("vice_start")).upper())
            self.assertIn("running already", await s.fails("vice_start"))
            screen = await s.ok("type_text", text='10 print 6*7;"ok"\n20 poke 53280,2\nrun\n')
            self.assertIn("42 OK", screen.upper())
            self.assertRegex(await s.ok("read_memory", start="$d020", length=1), "^d020  [0-9a-f]2")
            await s.ok("write_memory", start="c000", data="a9 07 8d 21 d0 4c 05 c0")
            self.assertIn("c000  a9 07 8d 21 d0 4c 05 c0", await s.ok("read_memory", start="c000", length=8))
            self.assertIn("STA $D021", await s.ok("disassemble", start="c000", end="c007"))
            await s.ok("set_register", name="pc", value="c000")
            self.assertIn("PC=c000", await s.ok("registers"))
            self.assertIn("c002", await s.ok("step"))
            # the ROM below the same address
            self.assertIn("e000  85 56", await s.ok("read_memory", start="e000", length=2, bank="rom"))
            await s.ok("read_memory", start="0300", length=2, device=8)
            for name, arguments, text in (
                    ("read_memory", {"start": "xyz"}, "hexadecimal"), ("read_memory", {"start": "ffff", "length": 2}, "range"),
                    ("read_memory", {"start": "49152"}, "is $c000"), ("disassemble", {"start": "0", "end": "12345"}, "is $3039"),
                    ("read_memory", {"start": "0", "bank": "nix"}, "possible: "), ("write_memory", {"start": "0", "data": "1"}, "hex"),
                    ("set_register", {"name": "A", "value": "100"}, "8 bits"), ("run", {"frames": 0}, "between"),
                    ("run", {"frames": 40000}, "between"), ("type_text", {"text": "ä"}, "keyboard"),
                    ("vice_start", {"machine": "c65"}, "")):
                self.assertIn(text, await s.fails(name, **arguments))

    async def test_run_and_checkpoints(self):
        async with Session() as s:
            await s.ok("vice_start")
            before = await s.ok("registers")
            await asyncio.sleep(0.5)
            self.assertEqual(before, await s.ok("registers"))
            for arguments, count in (({"cycles": 1000000}, 1000000), ({"cycles": 5}, 5), ({"cycles": 70000, "warp": False}, 70000)):
                cycles = int((await s.ok("run", **arguments)).split()[1])
                self.assertTrue(count <= cycles < count + 100, (arguments, cycles))
            self.assertAlmostEqual(int((await s.ok("run", frames=100)).split()[1]), 100 * 63 * 312, delta=20000)
            self.assertIn("Checkpoint 1", await s.ok("add_checkpoint", start="ea31"))
            self.assertIn("checkpoint 1 was hit", await s.ok("run"))
            self.assertIn("ea31", await s.ok("list_checkpoints"))
            # free running notices the stop as well
            await s.ok("resume")
            await asyncio.sleep(0.5)
            self.assertIn("checkpoint 1 was hit", await s.ok("status"))
            self.assertEqual("Deleted checkpoint 1: exec $ea31.", await s.ok("delete_checkpoint", checkpoint=1))
            self.assertIn("exist", await s.fails("delete_checkpoint", checkpoint=1))
            self.assertIn("A == $05", await s.fails("add_checkpoint", start="c000", condition="A = 5"))
            self.assertIn("No breakpoints", await s.ok("list_checkpoints"))
            await s.ok("add_checkpoint", start="d020", on_exec=False, on_store=True, condition="A == $05")
            self.assertIn("Stopped early", await s.ok("type_text", text="poke 53280,5\n") + await s.ok("run"))
            await s.ok("monitor_command", command="del")
            await s.ok("add_checkpoint", start="1000", end="10ff", on_load=True, on_store=True, on_exec=False, device=8)
            number = int((await s.ok("list_checkpoints")).split(":")[1].split()[0])
            self.assertIn("load/store $1000-$10ff of drive 8", await s.ok("delete_checkpoint", checkpoint=number))
            # keeps running across other calls after resume
            await s.ok("resume")
            first = await s.ok("read_memory", start="a0", length=3)
            await asyncio.sleep(0.5)
            self.assertNotEqual(first, await s.ok("read_memory", start="a0", length=3))
            self.assertIn("running", await s.ok("status"))
            await s.ok("pause")
            self.assertIn("paused", await s.ok("status"))
            self.assertIn("RROR", await s.fails("monitor_command", command="blah"))
            # JAM
            await s.ok("write_memory", start="c000", data="02")
            await s.ok("set_register", name="PC", value="c000")
            self.assertIn("JAM", await s.ok("run"))
            self.assertIn("Ready", await s.ok("reset"))
            self.assertIn("42", await s.ok("type_text", text="print 6*7\n"))

    async def test_media_and_snapshots(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            program = folder / "hallo.prg"
            program.write_bytes(bytes.fromhex("0108 0f08 0a00 99 22 48414c4c4f4d4350 22 0000 00".replace(" ", "")))
            for disk, name in (("ä eins.d64", "erste"), ("zwei.d64", "zweite")):
                subprocess.run([BIN / "c1541", "-format", f"{name},01", "d64", folder / "d.d64", "-write", program, "hallo"],
                               check=True, capture_output=True)
                (folder / "d.d64").replace(folder / disk)
            async with Session() as s:
                await s.ok("vice_start")
                await s.ok("attach_image", path=str(folder / "ä eins.d64"))
                self.assertIn("ERSTE", (await s.ok("monitor_command", command="list")).upper())
                await s.ok("type_text", text='load"$",8\n')
                await s.ok("run", frames=400)
                self.assertIn("ERSTE", (await s.ok("type_text", text="list\n")).upper())
                await s.ok("attach_image", path=str(folder / "zwei.d64"))
                self.assertIn("ZWEITE", (await s.ok("monitor_command", command="list")).upper())
                await s.ok("detach_image")
                self.assertIn("does not exist", await s.fails("attach_image", path=str(folder / "nix.d64")))
                for file in (program, folder / "zwei.d64"):
                    self.assertIn("HALLOMCP", (await s.ok("autostart", path=str(file), frames=1500)).upper(), file)
                state = str(folder / "stand.vsf")
                await s.ok("save_snapshot", path=state)
                old = await s.ok("registers")
                await s.ok("run", frames=33)
                await s.ok("write_memory", start="0400", data="00" * 1000)
                await s.ok("load_snapshot", path=state)
                self.assertEqual(old, await s.ok("registers"))
                self.assertIn("HALLOMCP", (await s.ok("screen_text")).upper())
                # relative paths belong to the folder work
                relative = vice_client.WORK / "test-relative.vsf"
                try:
                    self.assertIn(str(relative), await s.ok("save_snapshot", path=relative.name))
                    self.assertTrue(relative.is_file())
                    await s.ok("load_snapshot", path=relative.name)
                finally:
                    relative.unlink(missing_ok=True)
                self.assertIn("not a VICE snapshot", await s.fails("load_snapshot", path=str(program)))
                await s.ok("vice_stop")
                await s.ok("vice_start", machine="xvic")
                self.assertRegex(await s.fails("load_snapshot", path=state), "C64SC.*xvic")

    async def test_autostart_and_drives(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            files = []
            for word in ("EINS", "ZWEI"):
                file = folder / f"{word}.prg"
                file.write_bytes(bytes.fromhex("01080d080a009922") + word.encode() * 2 + bytes.fromhex("22000000"))
                files += ["-write", file, word.lower()]
            disk = folder / "disk.d64"
            subprocess.run([BIN / "c1541", "-format", "disk,01", "d64", disk, *files], check=True, capture_output=True)
            program = (folder / "EINS.prg").read_bytes()
            tape = folder / "band.t64"
            tape.write_bytes(b"C64S tape image file".ljust(32, b"\0") + bytes.fromhex("0001010001000000") + b"BAND".ljust(24)
                             + bytes.fromhex("01820108") + (0x801 + len(program) - 2).to_bytes(2, "little") + b"\0\0"
                             + (96).to_bytes(4, "little") + b"\0" * 4 + b"EINS".ljust(16) + program[2:])
            for name in ("kaputt.d64", "kaputt.tap", "kaputt.t64", "kaputt.crt"):
                (folder / name).write_bytes(b"kaputt")
            async with Session() as s:
                await s.ok("vice_start")
                for index, word in ((0, "EINSEINS"), (1, "EINSEINS"), (2, "ZWEIZWEI")):
                    self.assertIn(word, (await s.ok("autostart", path=str(disk), file_index=index, frames=1200)).upper())
                error = (await s.fails("autostart", path=str(disk), file_index=3)).upper()
                self.assertTrue("FILE 3" in error and '"ZWEI"' in error, error)
                self.assertIn("negative", await s.fails("autostart", path=str(disk), file_index=-1))
                for name in ("kaputt.d64", "kaputt.tap", "kaputt.t64", "kaputt.crt"):
                    self.assertIn("image", await s.fails("autostart", path=str(folder / name)), name)
                self.assertIn("EINSEINS", (await s.ok("autostart", path=str(tape), frames=1200)).upper())
                self.assertIn("out of range", await s.fails("attach_image", path=str(disk), unit=-1))
                # drive 9 is off, the hint tells how to change that
                await s.ok("reset")
                self.assertEqual("Attached.", await s.ok("attach_image", path=str(disk)))
                self.assertIn("one drive at a time", await s.fails("attach_image", path=str(disk), unit=9))
                await s.ok("detach_image")
                self.assertIn("switched off", await s.ok("attach_image", path=str(disk), unit=9))
                self.assertIn("NOT PRESENT", (await s.ok("type_text", text='load"zwei",9\n')).upper())
                hint = await s.ok("attach_image", path=str(disk), unit=9)
                kind = hint.split("value ")[1].split(",")[0]
                await s.ok("change_setting", name="Drive9Type", value=kind)
                self.assertEqual("Attached.", await s.ok("attach_image", path=str(disk), unit=9))
                await s.ok("run", frames=200)
                await s.ok("type_text", text='load"zwei",9\n')
                await s.ok("run", frames=600)
                self.assertIn("ZWEIZWEI", (await s.ok("type_text", text="run\n")).upper())
                self.assertEqual("VICE has quit.", await s.ok("vice_stop"))
                self.assertIn("not running", await s.ok("vice_stop"))

    async def test_screen_text(self):
        async with Session() as s:
            lines = (await s.ok("vice_start")).split("\n")
            self.assertEqual(len(lines), 5, lines)  # two of the server, three of BASIC
            self.assertIn("only blank lines", await s.ok("type_text", text='poke 204,1:print chr$(147):wait 1,0\n'))
        for machine, command in (("x64sc", "poke 53265,59"), ("x128", "graphic 1,1"), ("xplus4", "graphic 1,1")):
            async with Session() as s:
                await s.ok("vice_start", machine=machine)
                self.assertIn("use screenshot", await s.ok("type_text", text=command + "\n"), machine)
                self.assertIn("use screenshot", await s.ok("screen_text"), machine)

    async def test_screenshot_joystick_settings(self):
        async with Session() as s:
            await s.ok("vice_start")
            await s.ok("write_memory", start="c000", data="78 ad 00 dc 8d 00 04 4c 01 c0")
            await s.ok("write_memory", start="d020", data="02")
            await s.ok("set_register", name="PC", value="c000")
            for directions, value in ((["left", "fire"], 0x7F & ~0x14), (["up"], 0x7E), ([], 0x7F)):
                await s.ok("joystick", directions=directions)
                self.assertIn(f"0400  {value:02x}", await s.ok("read_memory", start="0400", length=1))
            await s.ok("run", frames=5)
            self.assertIn("0400  7f", await s.ok("read_memory", start="0400", length=1))
            await s.ok("run", frames=100)
            image = await s.ok("screenshot")
            self.assertEqual(image.mime_type, "image/png")
            picture = base64.b64decode(image.data)
            (HERE / "work/test-c64.png").write_bytes(picture)
            self.assertTrue(picture.startswith(b"\x89PNG") and len(picture) > 1000)
            self.assertIn("Drive8Type=", await s.ok("list_settings", contains="drive8type"))
            self.assertEqual("SidModel=1", await s.ok("change_setting", name="SidModel", value="1"))
            self.assertIn("whole number", await s.fails("change_setting", name="SidModel", value="x"))
            self.assertIn("Unknown", await s.fails("change_setting", name="Nix", value="1"))


class Machines(unittest.IsolatedAsyncioTestCase):
    async def check(self, machine):
        async with Session() as s:
            boot = (await s.ok("vice_start", machine=machine)).upper()
            self.assertIn("READY", boot)
            self.assertIn("42", await s.ok("type_text", text="print 6*7\n"))
            image = await s.ok("screenshot")
            (HERE / f"work/test-{machine}.png").write_bytes(base64.b64decode(image.data))
            if machine == "x128":
                await s.ok("screenshot", vdc=True)
            await s.ok("reset")
            self.assertIn("56", await s.ok("type_text", text="print 7*8\n"))
            await s.ok("step", count=3)
            await s.ok("monitor_command", command="io")
            with tempfile.TemporaryDirectory() as folder:
                disk = Path(folder) / "neun.d64"
                subprocess.run([BIN / "c1541", "-format", "neun,01", "d64", disk], check=True, capture_output=True)
                self.assertIn("name Drive9Type", await s.ok("attach_image", path=str(disk), unit=9))
                await s.ok("vice_stop")


def _machine_test(machine):
    async def test(self):
        await self.check(machine)
    return test


for _machine in vice_client.MACHINES[1:]:
    setattr(Machines, f"test_{_machine}", _machine_test(_machine))


class Connect(unittest.IsolatedAsyncioTestCase):
    async def test_foreign_emulator_survives(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with tempfile.TemporaryDirectory() as folder:
            process = subprocess.Popen(
                [BIN / "x64sc", "-config", Path(folder) / "v.ini", "-sounddev", "dummy", "-binarymonitor",
                 "-binarymonitoraddress", f"ip4://127.0.0.1:{port}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                async with Session() as s:
                    self.assertIn("No VICE", await s.fails("vice_connect", port=1))
                    for _ in range(5):
                        if not (await s.raw("vice_connect", port=port)).is_error:
                            break
                    await s.ok("run", frames=200)
                    self.assertIn("42", await s.ok("type_text", text="print 6*7\n"))
                    # Our checkpoints are removed, the ones of the user stay, even where VICE has given
                    # the number of one of ours to them.
                    await s.ok("add_checkpoint", start="ea31")
                    await s.ok("monitor_command", command="del 1")
                    await s.ok("monitor_command", command="break c123")
                    await s.ok("add_checkpoint", start="c456")
                    stopped = await s.ok("vice_stop")
                    self.assertEqual("Disconnected, VICE runs on. Checkpoints deleted there: exec $c456.", stopped)
                    self.assertIn("not running", await s.ok("status"))
                    self.assertIsNone(process.poll())
                    # VICE runs on after we left
                    await s.ok("vice_connect", port=port)
                    left = await s.ok("list_checkpoints")
                    self.assertTrue("c123" in left and "c456" not in left, left)
                    first = await s.ok("read_memory", start="a0", length=3)
                    self.assertEqual("Disconnected, VICE runs on.", await s.ok("vice_stop"))
                    await asyncio.sleep(0.5)
                    await s.ok("vice_connect", port=port)
                    self.assertNotEqual(first, await s.ok("read_memory", start="a0", length=3))
                    # the user closes VICE
                    process.kill()
                    process.wait()
                    self.assertIn("lost", await s.fails("run"))
                    self.assertIn("vice_start", await s.fails("run"))
            finally:
                process.kill()
                process.wait()


class Shutdown(unittest.IsolatedAsyncioTestCase):
    async def test_killed_server_leaves_no_emulator(self):
        code = "import vice_client,os;v=vice_client.Vice();v.start();print(v.process.pid,flush=True);os._exit(1)"
        out = subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True).stdout
        if sys.platform != "win32":
            self.skipTest("only implemented on Windows")
        for _ in range(20):
            listing = subprocess.run(["tasklist", "/fi", f"pid eq {int(out)}"],
                                     capture_output=True, text=True, errors="replace").stdout
            if "x64sc" not in listing:
                return
            await asyncio.sleep(0.5)
        self.fail("VICE is still running")


if __name__ == "__main__":
    unittest.main()

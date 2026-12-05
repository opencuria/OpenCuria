"""Live clipboard-selection integration tests using an isolated local Xvnc.

These tests deliberately exercise the guest helper as a separate Python process,
with a real Tk Text widget, XFixes selection-owner events, xclip, and xdotool.
They never connect to the runner's desktop display or monkeypatch clipboard code.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes.util
import importlib.util
import json
import os
import secrets
import shutil
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

_HELPER = (
    Path(__file__).parents[2] / "src/services/sessions/desktop/clipboard_selection.py"
)
# A valid 1x1 PNG, used to make xclip advertise an actual image-only clipboard.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/f4sAAAAASUVORK5CYII="
)
_X11_OWNER = r"""
import ctypes
import ctypes.util

x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
x11.XOpenDisplay.restype = ctypes.c_void_p
x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
x11.XInternAtom.restype = ctypes.c_ulong
x11.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
x11.XGetSelectionOwner.restype = ctypes.c_ulong
x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
display = x11.XOpenDisplay(None)
if not display:
    raise SystemExit("could not open isolated X display")
selection = x11.XInternAtom(display, b"CLIPBOARD", 0)
print(x11.XGetSelectionOwner(display, selection))
x11.XCloseDisplay(display)
"""

_TK_SERVER = r"""
import json
import select
import sys
import tkinter as tk

root = tk.Tk()
root.title("OpenCuria live clipboard integration")
text = tk.Text(root)
text.pack()
text.focus_force()

def read_commands():
    if select.select([sys.stdin], [], [], 0)[0]:
        line = sys.stdin.readline()
        if line:
            command = json.loads(line)
            text.delete("1.0", "end")
            text.insert("1.0", command["text"])
            text.tag_remove("sel", "1.0", "end")
            if command["selected"]:
                text.tag_add("sel", "1.0", "end-1c")
            root.deiconify()
            root.lift()
            root.focus_force()
            text.focus_force()
            root.update_idletasks()
            print("ACK", flush=True)
    root.after(10, read_commands)

root.deiconify()
root.update()
root.after(10, read_commands)
print("READY", flush=True)
root.mainloop()
"""


_REQUIRED = ("Xvnc", "xclip", "xdotool", "xdpyinfo")
_MISSING = [name for name in _REQUIRED if shutil.which(name) is None]

pytestmark = [
    pytest.mark.skipif(
        bool(_MISSING),
        reason="missing live X11 integration tools: " + ", ".join(_MISSING),
    ),
    pytest.mark.skipif(
        importlib.util.find_spec("tkinter") is None,
        reason="Python tkinter is unavailable",
    ),
    pytest.mark.skipif(
        not ctypes.util.find_library("Xfixes"), reason="libXfixes is unavailable"
    ),
]


@dataclass(frozen=True)
class _Run:
    """Exit status and raw output of one finished X11 client."""

    returncode: int
    stdout: bytes
    stderr: bytes


async def _run(argv: list[str], env: dict[str, str], timeout: float) -> _Run:
    """Run an X11 client to completion (argv list, no shell), keeping raw bytes."""
    process = await asyncio.create_subprocess_exec(
        *argv,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode is not None
    return _Run(process.returncode, stdout, stderr)


async def _until(probe: Callable[[], Awaitable[bool]], timeout: float) -> bool:
    """Whether *probe* succeeds within *timeout* seconds (polled every 20 ms)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not await probe():
        if loop.time() > deadline:
            return False
        await asyncio.sleep(0.02)
    return True


async def _stop(process: asyncio.subprocess.Process) -> None:
    """Terminate a long-running X11 helper and reap it."""
    if process.returncode is not None:
        return
    process.terminate()
    try:
        await asyncio.wait_for(process.wait(), 3)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()


@dataclass
class LiveDisplay:
    """An isolated Xvnc display with a Tk text window driven over its stdio."""

    env: dict[str, str]
    tk: asyncio.subprocess.Process
    owners: list[asyncio.subprocess.Process]

    async def set_tk_text(self, value: str, *, selected: bool) -> None:
        assert self.tk.stdin is not None
        assert self.tk.stdout is not None
        command = json.dumps({"text": value, "selected": selected}, ensure_ascii=False)
        self.tk.stdin.write((command + "\n").encode("utf-8"))
        await self.tk.stdin.drain()
        line = await asyncio.wait_for(self.tk.stdout.readline(), 3)
        assert line.strip() == b"ACK", "Tk did not acknowledge the text update"

    async def run_helper(self, key: str = "ctrl") -> _Run:
        return await _run([sys.executable, str(_HELPER), key], self.env, 4)

    async def clipboard_owner(self) -> int:
        result = await _run([sys.executable, "-c", _X11_OWNER], self.env, 2)
        assert result.returncode == 0, result.stderr
        return int(result.stdout)

    async def read_clipboard(self, target: str = "UTF8_STRING") -> bytes:
        argv = ["xclip", "-selection", "clipboard", "-out", "-target", target]
        result = await _run(argv, self.env, 2)
        assert result.returncode == 0, "could not read the X11 clipboard"
        return result.stdout

    async def own_clipboard(
        self, data: bytes, target: str, published: Callable[[_Run], bool]
    ) -> asyncio.subprocess.Process:
        """Make an xclip process the CLIPBOARD owner of *data* as *target*."""
        argv = ["xclip", "-quiet", "-selection", "clipboard", "-in"]
        if target != "UTF8_STRING":
            argv += ["-target", target]
        owner = await asyncio.create_subprocess_exec(
            *argv,
            "-loops",
            "0",
            env=self.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self.owners.append(owner)
        assert owner.stdin is not None
        owner.stdin.write(data)
        await owner.stdin.drain()
        owner.stdin.close()
        probe_target = "TARGETS" if target != "UTF8_STRING" else target
        probe = ["xclip", "-selection", "clipboard", "-out", "-target", probe_target]

        async def ready() -> bool:
            return published(await _run(probe, self.env, 1))

        if not await _until(ready, 2):
            await _stop(owner)
            pytest.fail(f"xclip did not publish the {target} test clipboard")
        return owner

    async def set_clipboard_text(self, value: str) -> None:
        encoded = value.encode("utf-8")
        await self.own_clipboard(
            encoded,
            "UTF8_STRING",
            lambda result: result.returncode == 0 and result.stdout == encoded,
        )

    async def set_image_clipboard(self) -> asyncio.subprocess.Process:
        return await self.own_clipboard(
            _PNG,
            "image/png",
            lambda result: result.returncode == 0 and b"image/png" in result.stdout,
        )


async def _start_xvnc(env: dict[str, str]) -> asyncio.subprocess.Process:
    """Start Xvnc on a random high display and wait until it accepts clients.

    Xvnc's -displayfd mode chooses display :0 when it is open, while it
    daemonizes by default. A random high display with both ports explicit
    keeps its long-running process owned by this fixture.
    """
    number = 100 + secrets.randbelow(19_900)
    env["DISPLAY"] = f":{number}"
    server = await asyncio.create_subprocess_exec(
        shutil.which("Xvnc") or "Xvnc",
        f":{number}",
        "-geometry",
        "800x600",
        "-depth",
        "24",
        "-SecurityTypes",
        "None",
        "-localhost",
        "-interface",
        "127.0.0.1",
        "-rfbport",
        str(20_000 + number),
        "-noWebsocket",
        "-nolisten",
        "tcp",
        "-quiet",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )

    async def accepting() -> bool:
        if server.returncode is not None:
            raise RuntimeError("isolated Xvnc exited during startup")
        return (await _run(["xdpyinfo"], env, 1)).returncode == 0

    if not await _until(accepting, 8):
        await _stop(server)
        raise RuntimeError("isolated Xvnc did not accept X11 clients")
    return server


@pytest.fixture
async def display() -> AsyncIterator[LiveDisplay]:
    """An isolated Xvnc server and Tk text window, both stopped afterwards."""
    env = os.environ.copy()
    server = await _start_xvnc(env)
    live: LiveDisplay | None = None
    try:
        tk = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            _TK_SERVER,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        live = LiveDisplay(env, tk, [])
        assert tk.stdout is not None
        ready = await asyncio.wait_for(tk.stdout.readline(), 8)
        if ready.strip() != b"READY":
            raise RuntimeError("Tk clipboard test window did not start")
        yield live
    finally:
        if live is not None:
            for process in [*live.owners, live.tk]:
                await _stop(process)
        await _stop(server)


async def test_repeated_and_changed_selection_returns_fresh_tk_copy(
    display: LiveDisplay,
) -> None:
    same_text = "identical selection — 日本語 🧪"
    await display.set_tk_text(same_text, selected=True)

    first = await display.run_helper()
    assert first.returncode == 0, first.stderr.decode("utf-8", "replace")
    assert first.stdout == same_text.encode("utf-8")

    # A second copy must be observed even though bytes have not changed.
    second = await display.run_helper()
    assert second.returncode == 0, second.stderr.decode("utf-8", "replace")
    assert second.stdout == same_text.encode("utf-8")

    new_text = "fresh selection changed between copies — 🛰"
    await display.set_tk_text(new_text, selected=True)
    third = await display.run_helper()
    assert third.returncode == 0, third.stderr.decode("utf-8", "replace")
    assert third.stdout == new_text.encode("utf-8")


async def test_no_selection_fails_without_returning_or_replacing_existing_text(
    display: LiveDisplay,
) -> None:
    old_text = "preserve existing plain clipboard text"
    await display.set_clipboard_text(old_text)
    await display.set_tk_text("there is no selected range", selected=False)

    result = await display.run_helper()
    assert result.returncode != 0
    assert result.stdout == b""
    assert result.stderr == b"clipboard selection failed\n"
    assert await display.read_clipboard() == old_text.encode("utf-8")


async def test_image_only_clipboard_is_replaced_only_after_fresh_tk_selection(
    display: LiveDisplay,
) -> None:
    await display.set_image_clipboard()
    fresh_text = "selected after an image clipboard — 🌈"
    await display.set_tk_text(fresh_text, selected=True)
    result = await display.run_helper()
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert result.stdout == fresh_text.encode("utf-8")
    assert await display.read_clipboard() == fresh_text.encode("utf-8")


async def test_no_selection_preserves_image_only_clipboard_and_owner(
    display: LiveDisplay,
) -> None:
    await display.set_image_clipboard()
    original_owner = await display.clipboard_owner()
    await display.set_tk_text("there is no selected range", selected=False)

    result = await display.run_helper()
    assert result.returncode != 0
    assert result.stdout == b""
    assert result.stderr == b"clipboard selection failed\n"
    assert await display.clipboard_owner() == original_owner
    assert await display.read_clipboard("image/png") == _PNG


async def test_large_multiline_unicode_selection_is_copied_without_loss(
    display: LiveDisplay,
) -> None:
    line = "Selection — 日本語 Ελληνικά café\n"
    selected = line * 1_000
    assert len(selected.encode("utf-8")) > 20000
    await display.set_tk_text(selected, selected=True)

    result = await display.run_helper()
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert result.stdout == selected.encode("utf-8")

"""Bounded Linux desktop I/O for the workspace Computer Use runtime.

This helper has no model, prompts, credentials or agent loop. Each request is
an operation on an explicitly bound X11 window. Accessibility is read directly
from the AT-SPI D-Bus interfaces with pipelined requests; its absence is
reported as a limited X11 tree rather than invented elements.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
from typing import TYPE_CHECKING, Any

from common import MAX_LINE, DriverError, in_thread, log
from driver import LinuxDriver

if TYPE_CHECKING:
    from types import FrameType


def error_reply(exc: BaseException) -> dict[str, Any]:
    """Return an actionable protocol error; raw D-Bus failures are explained."""
    code, message = getattr(exc, "code", None), str(exc)
    if not isinstance(exc, DriverError) and any(
        name in f"{type(exc).__name__} {message}"
        for name in ("BadDrawable", "BadWindow")
    ):
        code, message = (
            "WINDOW_CLOSED",
            (
                "The window closed during the operation; find the window that replaced "
                "it with cua.listWindows() and bind it with cua.getApp(...)"
            ),
        )
    elif not isinstance(exc, DriverError) and "UnknownObject" in message:
        code, message = (
            "STALE_ELEMENT",
            (
                "An accessibility element disappeared during the operation; "
                "read the state again and retry"
            ),
        )
    elif not isinstance(exc, DriverError) and "g-dbus-error" in message:
        code, message = (
            "ACCESSIBILITY_ERROR",
            (
                "The application did not answer an accessibility request: "
                + message.rsplit(":", 1)[-1].strip()[:300]
            ),
        )
    return {
        "ok": False,
        "code": code if isinstance(code, str) else "NATIVE_ERROR",
        "error": message[:1500] or type(exc).__name__,
        "effect_status": "unknown",
    }


def _terminate(_signal: int, _frame: FrameType | None) -> None:
    sys.exit(0)


async def main() -> None:
    """Serve JSON lines until EOF, releasing native input on every exit path."""
    # Third-party X11/GI libraries can write directly to stdout. Keep the
    # protocol on a private non-inherited descriptor and redirect all ambient
    # Python/C stdout to stderr before initializing native libraries.
    protocol_output = os.fdopen(
        os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1
    )
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    driver: LinuxDriver | None = None
    pump: asyncio.Task[None] | None = None
    try:
        driver = LinuxDriver()
        signal.signal(signal.SIGTERM, _terminate)
        pump = asyncio.create_task(driver.pump_events())
        while True:
            line = await in_thread(sys.stdin.buffer.readline, MAX_LINE + 1)
            if not line:
                break
            identifier: Any = None
            try:
                if len(line) > MAX_LINE:
                    raise DriverError(
                        "INPUT_LIMIT", "Native request exceeds its byte limit"
                    )
                request = json.loads(line)
                identifier = request["id"]
                result = await driver.dispatch(request["op"], request.get("args") or {})
                reply = {"id": identifier, "ok": True, "output": result}
            except Exception as exc:  # noqa: BLE001 -- bound native protocol failures
                reply = {"id": identifier, **error_reply(exc)}
            protocol_output.write(json.dumps(reply, ensure_ascii=False) + "\n")
            protocol_output.flush()
    except Exception as exc:  # noqa: BLE001 -- keep native diagnostics on stderr
        log.error("computer_use_driver_failed", error_type=type(exc).__name__)
    finally:
        if pump is not None:
            pump.cancel()
        if driver is not None:
            driver.end()
            if driver.atspi is not None:
                with contextlib.suppress(Exception):
                    driver.atspi.unlisten()
            driver.connection.close()
        protocol_output.close()


if __name__ == "__main__":
    asyncio.run(main())

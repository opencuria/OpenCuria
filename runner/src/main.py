"""Runner entry point — WebSocket daemon that connects to the backend.

Usage:
    python -m src                # connect to backend via WebSocket
    python -m src --api-token <token>  # with explicit token
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from typing import Annotated, NoReturn

import structlog
import typer
from pydantic import ValidationError
from typing_extensions import TypedDict

from .application import RunnerApplication
from .config import RunnerSettings
from .runtime.qemu.runtime import QemuRuntime
from .service import WorkspaceService
from .services import systemd

#: Seconds for the orderly stop; systemd kills the runner after 90.
_STOP_TIMEOUT = 80.0


class _Overrides(TypedDict, total=False):
    """Settings given on the command line; they win over the environment."""

    backend_url: str
    api_token: str


def _configure_logging(settings: RunnerSettings) -> None:
    """Set up structlog with the configured format and level."""
    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.TimeStamper(fmt="iso"),
    ]

    renderers: list[structlog.types.Processor] = (
        [structlog.processors.format_exc_info, structlog.processors.JSONRenderer()]
        if settings.log_format == "json"
        # The default shows the variables of every frame, and with them secrets.
        else [
            structlog.dev.ConsoleRenderer(
                exception_formatter=structlog.dev.plain_traceback
            )
        ]
    )

    structlog.configure(
        processors=[*shared_processors, *renderers],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, settings.log_level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def _load_settings(overrides: _Overrides) -> RunnerSettings:
    """Return the settings with CLI *overrides*; exit with code 2 if invalid."""
    try:
        return RunnerSettings(**overrides)
    except ValidationError as exc:
        lines = ["Invalid runner configuration:"]
        for error in exc.errors(include_url=False):
            field = "_".join(str(part) for part in error["loc"]).upper()
            message = error["msg"].removeprefix("Value error, ")
            lines.append(f"  RUNNER_{field}: {message}" if field else f"  {message}")
        typer.echo("\n".join(lines), err=True)
        raise typer.Exit(code=2) from None


async def _run(settings: RunnerSettings) -> None:
    """Run until a signal asks for the end, then end the process.

    Whatever a guest does goes on without the runner, and its next process takes
    it over: also when this one is killed because it does not end in time.
    """
    log = structlog.get_logger("runner")
    asked_to_stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        # Another signal does not interrupt the orderly stop.
        loop.add_signal_handler(number, asked_to_stop.set)

    service = WorkspaceService(QemuRuntime(settings=settings), settings)
    runner = RunnerApplication(service, settings)
    # The only one that works on this state from now on. What it waits for,
    # libvirt or the backend, is no reason for systemd to start another one.
    systemd.notify("READY=1")
    log.info("runner_starting", backend_url=settings.backend_url)
    watchdog = asyncio.create_task(systemd.feed_watchdog())
    running = asyncio.create_task(runner.start())
    signalled = asyncio.create_task(asked_to_stop.wait())
    await asyncio.wait({running, signalled}, return_when=asyncio.FIRST_COMPLETED)

    failed = running.done()
    if failed:
        error = None if running.cancelled() else running.exception()
        log.error("runner_fatal_error", exc_info=error)
    systemd.notify("STOPPING=1")
    running.cancel()
    stopping = asyncio.create_task(runner.stop())
    # Not cancelled then: what it hangs in may not be cancellable either.
    await asyncio.wait({stopping}, timeout=_STOP_TIMEOUT)
    if not stopping.done():
        log.warning("runner_stop_timed_out")
    elif error := stopping.exception():
        log.error("runner_stop_failed", exc_info=error)
    watchdog.cancel()
    log.info("runner_stopped")
    # Not after ``asyncio.run``: it waits for every thread, also a hanging one.
    _leave(int(failed))


def _leave(code: int) -> NoReturn:
    """End the process at once.

    Threads that wait for libvirt or a guest would hold the interpreter's normal
    end up; everything that has to last is on the disk.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


# ---------------------------------------------------------------------------
# Main Typer app
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="opencuria-runner",
    help="opencuria Runner — connects to the backend and executes workspace commands.",
    no_args_is_help=True,
)


@app.command()
def serve(
    backend_url: Annotated[
        str | None,
        typer.Option("--backend-url", "-b", help="Override backend WebSocket URL"),
    ] = None,
    api_token: Annotated[
        str | None,
        typer.Option("--api-token", help="Override API token"),
    ] = None,
) -> None:
    """Start the runner in daemon mode, connecting to the backend via WebSocket."""
    overrides: _Overrides = {}
    if backend_url:
        overrides["backend_url"] = backend_url
    if api_token:
        overrides["api_token"] = api_token
    settings = _load_settings(overrides)

    _configure_logging(settings)
    log = structlog.get_logger("runner")

    if not settings.api_token:
        log.error("api_token_required", hint="Set RUNNER_API_TOKEN or use --api-token")
        sys.exit(1)

    try:
        asyncio.run(_run(settings))
    except Exception:
        log.exception("runner_fatal_error")
        _leave(1)


def main() -> None:
    """Entry point for ``python -m src``; settings load once the CLI is parsed."""
    app()


if __name__ == "__main__":
    main()

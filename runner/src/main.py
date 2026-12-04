"""Runner entry point — WebSocket daemon that connects to the backend.

Usage:
    python -m src                # connect to backend via WebSocket
    python -m src --api-token <token>  # with explicit token
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Annotated

import structlog
import typer
from pydantic import ValidationError
from typing_extensions import TypedDict

from .application import RunnerApplication
from .config import RunnerSettings
from .runtime.qemu.runtime import QemuRuntime
from .service import WorkspaceService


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

    if settings.log_format == "json":
        renderer: structlog.types.Processor = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer()

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.format_exc_info,
            renderer,
        ],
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

    async def _run() -> None:
        runtime = QemuRuntime(settings=settings)
        await runtime.prepare_host()
        service = WorkspaceService(runtime, settings)
        await service.registry.sync_from_runtime()
        runner = RunnerApplication(service, settings)

        log.info(
            "runner_starting",
            backend_url=settings.backend_url,
        )

        try:
            await runner.start()
        except asyncio.CancelledError:
            log.info("runner_interrupted")
        except KeyboardInterrupt:
            log.info("runner_interrupted")
        except Exception:
            log.exception("runner_fatal_error")
        finally:
            await runner.stop()
            log.info("runner_stopped")

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass
    except asyncio.CancelledError:
        pass


def main() -> None:
    """Entry point for ``python -m src``; settings load once the CLI is parsed."""
    app()


if __name__ == "__main__":
    main()

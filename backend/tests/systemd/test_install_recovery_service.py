"""Preview installation is safe and renders the deployed worker supervision."""

import os
from pathlib import Path

from tests.apps.runners.support.workflows import run_program


def test_installer_preview_renders_watchdog_and_backend_dependency(tmp_path):
    backend = Path(__file__).resolve().parents[2]
    env_file = tmp_path / "backend % example.env"
    env_file.write_text("DJANGO_ENV=development\nAPI_PORT=8010\n")
    marker = tmp_path / "systemctl-called"
    executable_dir = tmp_path / "bin"
    executable_dir.mkdir()
    systemctl = executable_dir / "systemctl"
    systemctl.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 99\n")
    systemctl.chmod(0o755)
    environment = {**os.environ, "PATH": f"{executable_dir}:{os.environ['PATH']}"}
    output = tmp_path / "units"
    run_program(
        [
            "/bin/bash",
            str(backend / "systemd/install-recovery-service.sh"),
            "--no-activate",
            "--restart-runner",
            "opencuria-runner.service",
            "--release",
            "src-0123456789ab",
            "--env-file",
            str(env_file),
            "--output-dir",
            str(output),
        ],
        env=environment,
        check=True,
    )
    assert not marker.exists()
    unit = (output / "opencuria-recover-lifecycle.service").read_text()
    assert "Type=notify" in unit
    assert "WatchdogSec=90" in unit
    assert "PartOf=opencuria-backend.service" in unit
    assert f"WorkingDirectory={backend}" in unit
    assert f"EnvironmentFile={str(env_file).replace('%', '%%')}" in unit
    assert "__" not in unit
    dependency = output / "opencuria-backend.service.d/20-lifecycle-recovery.conf"
    assert (
        dependency.read_text() == "[Unit]\nWants=opencuria-recover-lifecycle.service "
        "opencuria-execution@src-0123456789ab.service\n"
    )

    api = (output / "opencuria-backend.service").read_text()
    assert "-m uvicorn config.asgi:application --workers 1" in api
    assert "Sockets=opencuria-backend.socket" in api
    assert "Environment=OPENCURIA_RELEASE=src-0123456789ab" in api
    assert f"WorkingDirectory={backend}" in api
    assert "__" not in api.replace("__init__", "")

    port = (output / "opencuria-backend.socket").read_text()
    assert "ListenStream=127.0.0.1:8010\n" in port
    assert "__" not in port

    execution = (output / "opencuria-execution@src-0123456789ab.service").read_text()
    assert "manage.py execute_harness" in execution
    assert "PartOf=" not in execution
    assert "Requires=" not in execution
    assert "Restart=on-failure" in execution
    assert "Environment=OPENCURIA_RELEASE=%i" in execution
    assert f"WorkingDirectory={backend}" in execution
    assert f"EnvironmentFile={str(env_file).replace('%', '%%')}" in execution
    assert "__" not in execution


def test_installer_rejects_execution_unit_collisions_and_invalid_names(tmp_path):
    backend = Path(__file__).resolve().parents[2]
    for name, expected in (
        ("opencuria-backend.service", "distinct units"),
        ("../outside.service", "Invalid systemd service name"),
    ):
        result = run_program(
            [
                "/bin/bash",
                str(backend / "systemd/install-recovery-service.sh"),
                "--no-activate",
                "--execution-service",
                name,
                "--output-dir",
                str(tmp_path / "units"),
            ]
        )
        assert result.returncode != 0
        assert expected in result.stderr
        assert not (tmp_path / "units").exists()


def test_the_api_starts_with_the_options_of_the_image():
    backend = Path(__file__).resolve().parents[2]
    entrypoint = (backend / "entrypoint.sh").read_text()
    command = entrypoint.split("exec uvicorn ", 1)[1].replace("\\\n", " ").split()
    script = (backend / "systemd/install-recovery-service.sh").read_text()
    rendered = script.split('"__API_COMMAND__": ', 1)[1].split("\n}", 1)[0]
    options = {word for word in command if word.startswith("--")}
    # Systemd opens the port.
    for option in options - {"--host", "--port"}:
        assert option in rendered


def test_an_api_unit_of_the_administrator_is_kept(tmp_path):
    backend = Path(__file__).resolve().parents[2]
    env_file = tmp_path / ".env"
    env_file.touch()
    unit = tmp_path / "units/opencuria-backend.service"
    unit.parent.mkdir()
    unit.write_text("[Service]\nExecStart=/usr/local/bin/my-api\n")
    run_program(
        [
            "/bin/bash",
            str(backend / "systemd/install-recovery-service.sh"),
            "--no-activate",
            "--env-file",
            str(env_file),
            "--output-dir",
            str(unit.parent),
        ],
        check=True,
    )
    assert "my-api" in unit.read_text()
    assert (unit.parent / "opencuria-recover-lifecycle.service").exists()

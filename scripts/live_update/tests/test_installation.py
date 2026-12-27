"""Tests for the installation under test: its programs are stand-ins."""

import json

import pytest

from live_update import installation as module
from live_update.installation import STEPS, Installation, everywhere
from live_update.tools import CLOCK, CheckError
from release.versions import required


@pytest.fixture
def directory(tmp_path, monkeypatch):
    """Return an installation of which the release 1.4 serves."""
    directory = tmp_path / "opencuria"
    for name in ("update", "runner"):
        (directory / name).mkdir(parents=True)
    (directory / "active.json").write_text('{"release": "r14", "version": "1.4"}')
    (directory / "runner" / "VERSION").write_text("1.3\n")
    monkeypatch.setattr(module, "DIRECTORY", directory)
    return directory


@pytest.fixture
def installed(directory, tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    return Installation(logs, "the-password")


def test_the_first_installation_gets_the_account_and_the_mirrors(installed, tmp_path):
    script = tmp_path / "install.sh"
    script.write_text('echo "$*"; echo "from $OPENCURIA_RELEASE_POINTERS"; exit 3\n')

    run = installed.install(script)

    run.expect(3)
    assert run.log.name == "installer-01-install.log"
    told, mirror = run.log.read_text().splitlines()
    assert told.startswith("full --insecure-http --yes")
    assert told.endswith("--admin-password the-password")
    assert mirror == "from http://10.213.0.2:8080/releases/pointers"


def test_another_exit_status_shows_the_end_of_the_log(installed, programs):
    programs.add("opencuria", "echo it broke; exit 1")

    with pytest.raises(CheckError, match=r"ends with 0\nSeen: 1, [^:]*:\nit broke"):
        installed.update().expect(0)
    assert programs.calls == ["opencuria update --yes"]


def test_an_installer_that_hangs_is_ended_with_everything_it_started(
    installed, programs, tmp_path
):
    still = tmp_path / "still"
    programs.add("opencuria", f"(sleep 1; touch '{still}') & wait")

    with pytest.raises(CheckError, match=r"did not end in 0 s"):
        installed.update().end(0.2)
    CLOCK.wait(1.2)
    assert not still.exists()


def test_the_settings_replace_what_was_there(installed, directory):
    server, runner = directory / ".env", directory / "runner" / ".env"
    server.write_text("SECRET=x\nPROVIDER_PRIVATE_HOSTS=old\n")
    runner.write_text("RUNNER_TOKEN=y\n")

    installed.configure()
    installed.configure()

    lines = server.read_text().splitlines()
    assert lines[0] == "SECRET=x"
    assert [one for one in lines if one.startswith("PROVIDER_PRIVATE_HOSTS")] == [
        "PROVIDER_PRIVATE_HOSTS=10.213.0.2"
    ]
    assert "RUNNER_WORKSPACE_ALLOWED_CIDRS=10.213.0.2/32" in runner.read_text()


def test_the_journal_says_when_a_step_is_reached(installed, directory, programs):
    record = directory / "update" / "journal.json"
    programs.add(
        "opencuria",
        "\n".join(
            f"echo '{json.dumps({'step': step})}' >'{record}'; sleep 0.05"
            for step in STEPS[1:6]
        ),
    )
    run = installed.update()

    installed.reached("migrate", run)

    assert STEPS.index(installed.journal()["step"]) >= STEPS.index("migrate")
    run.expect(0)
    record.unlink()
    installed.reached("cleanup", run)  # it is over: nobody waits for ever
    assert (installed.journal(), installed.result()) == ({}, {})


def test_only_workers_that_live_count(installed, programs):
    workers = [{"id": 1, "alive": True}, {"id": 2, "alive": False}]
    programs.add(
        "docker",
        f"""case "$1" in ps) echo backend-1 ;; exec) echo '{json.dumps({"workers": workers})}' ;; esac""",
    )

    assert installed.workers() == workers[:1]
    assert programs.calls[-1] == (
        "docker exec backend-1 python manage.py execution_status"
    )


def test_the_worker_before_has_to_be_gone(installed, programs, monkeypatch):
    monkeypatch.setattr(module, "_RETIRED", 0)
    monkeypatch.setattr(installed, "versions", lambda: {"execution": "1.4"})
    workers = [{"version": version, "alive": True} for version in ("1.3", "1.4")]
    monkeypatch.setattr(installed, "workers", lambda: workers)

    with pytest.raises(CheckError, match=r"only the worker of 1\.4\nSeen: .*'1\.3'"):
        installed.alone()
    del workers[0]
    assert installed.alone() == {"version": "1.4", "alive": True}


def test_the_database_knows_whose_runs_moved(installed, programs):
    programs.add("docker", "echo codex; echo native")

    assert installed.moved() == {"codex", "native"}
    assert "handover_count > 0" in programs.calls[0]


def test_two_containers_of_a_service_are_a_finding(installed, programs):
    programs.add("docker", "echo one; echo two")

    with pytest.raises(CheckError, match="one container of webapp"):
        installed.container("webapp")
    assert "label=opencuria.release=r14" in programs.calls[0]


def test_every_part_says_its_version(installed, programs):
    programs.add("docker", 'if [ "$1" = ps ]; then echo name; else echo 1.4; fi')

    versions = installed.versions()

    assert versions == {**everywhere(required("1.4")), "runner": "1.3"}

"""Tests for the command that compares every contract with the last release."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from contracts import __main__ as command
from contracts import rest
from contracts.compare import CONTRACTS
from release.git import Git
from release.tests.conftest import git, point
from release.tools import ReleaseError
from release.versions import required
from repo_rules.repository import REPO_ROOT
from repo_rules.word_ban import REGISTER, REGISTER_TABLE

Output = pytest.CaptureFixture[str]

BROKER = "contracts/broker/broker.schema.json"
PROXY = "contracts/push/proxy.schema.json"
RUNNER = "contracts/realtime/runner.schema.json"


def finding(*found: str) -> Callable[[str, str], list[str]]:
    """Return a comparison of the REST API that finds this."""

    def differences(older: str, newer: str) -> list[str]:
        assert older
        assert newer
        return list(found)

    return differences


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Git:
    """Commit the real contracts to a clone with a remote; the REST API agrees."""
    origin, root = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(root))
    for path in (REGISTER, rest.PATH, *(contract.path for contract in CONTRACTS)):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / path, root / path)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "First")
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "-q", "origin", "main")
    monkeypatch.setattr(command, "Git", lambda: Git(root))
    monkeypatch.setattr(rest, "differences", finding())
    return Git(root)


def release(clone: Git, name: str):
    clone.push_tag(required(name), clone.commit("HEAD"))
    point(clone)


def break_the_broker(clone: Git):
    path = clone.root / BROKER
    document = json.loads(path.read_text())
    del document["properties"]["broker_to_runner"]["properties"]["written"]
    path.write_text(json.dumps(document))


def test_without_a_release_everything_passes(clone: Git, capsys: Output):
    break_the_broker(clone)

    assert command.main([]) == 0
    assert "::notice::There is no release of main yet" in capsys.readouterr().out


def test_a_contract_that_agrees_passes(clone: Git, capsys: Output):
    release(clone, "1.0")

    assert command.main([]) == 0
    assert f"{BROKER}: nothing to break 1.0" in capsys.readouterr().out


def test_a_broken_contract_fails_and_is_named(clone: Git, capsys: Output):
    release(clone, "1.0")
    break_the_broker(clone)

    assert command.main([]) == 1
    output = capsys.readouterr().out
    assert f"{BROKER}: 1 to break 1.0" in output
    finding = "broker_to_runner written: this change does not know it"
    assert f"::error::{BROKER}: {finding}" in output


def test_a_broken_rest_api_fails(
    clone: Git, capsys: Output, monkeypatch: pytest.MonkeyPatch
):
    release(clone, "1.0")
    monkeypatch.setattr(rest, "differences", finding("GET /x/: gone"))

    assert command.main([]) == 1
    assert f"::error::{rest.PATH}: GET /x/: gone" in capsys.readouterr().out


def announce(clone: Git, *parts: str, ends: str = "2.0"):
    """Release 1.0 with an entry whose end takes *parts* of the contracts along."""
    entry = (
        f"[{REGISTER_TABLE}.old-way]",
        'grenze = "runner-broker"',
        'veraltet_seit = "1.0"',
        f'entfernen_in = "{ends}"',
        f"vertrag = {json.dumps(parts)}",
    )
    register = clone.root / REGISTER
    register.write_text("\n".join(["hauptversion = 1", *entry, ""]))
    git(clone.root, "commit", "-q", "-a", "-m", "Announce")
    release(clone, "1.0")


def next_major(clone: Git):
    """Start the next major version, whose register lacks what expired."""
    (clone.root / REGISTER).write_text("hauptversion = 2\n")


def test_a_new_major_version_drops_what_the_last_release_announced(
    clone: Git, capsys: Output
):
    announce(clone, f"{BROKER}: broker_to_runner written")
    next_major(clone)
    break_the_broker(clone)

    assert command.main([]) == 0
    output = capsys.readouterr().out
    assert f"::notice::{BROKER}: broker_to_runner written: this change" in output
    assert "::error::" not in output


@pytest.mark.parametrize(
    ("part", "ends", "major"),
    [
        (f"{BROKER}: broker_to_runner writ", "2.0", 2),
        (f"{PROXY}: broker_to_runner written", "2.0", 2),
        (f"{BROKER}: broker_to_runner written", "3.0", 2),
        (f"{BROKER}: broker_to_runner written", "2.0", 1),
    ],
    ids=["another message", "another contract", "later", "same major version"],
)
def test_nothing_else_goes_with_a_new_major_version(
    clone: Git, capsys: Output, part: str, ends: str, major: int
):
    """The update to it still runs beside the last release before it."""
    announce(clone, part, ends=ends)
    if major == 2:
        next_major(clone)
    break_the_broker(clone)

    assert command.main([]) == 1
    assert f"::error::{BROKER}: broker_to_runner written" in capsys.readouterr().out


def test_the_push_proxy_serves_every_major_version(clone: Git, capsys: Output):
    announce(clone, PROXY)
    next_major(clone)
    path = clone.root / PROXY
    path.write_text(
        path.read_text().replace('"unregistered": 410', '"unregistered": 404')
    )

    assert command.main([]) == 1
    assert f"::error::{PROXY}: x-error-status unregistered" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("definition", "message"),
    [
        ("RunnerRegister", "runner_to_backend runner:register payload"),
        ("RunnerHeartbeat", "runner_to_backend runner:heartbeat payload"),
        ("RunnerUpdate", "backend_to_runner_calls runner:update payload"),
        ("RunnerUpdateAck", "backend_to_runner_calls runner:update ack"),
        ("RunnerUpdateState", "runner_to_backend runner:update_status payload"),
    ],
)
def test_every_runner_can_be_updated_by_every_major_version(
    clone: Git, capsys: Output, definition: str, message: str
):
    announce(clone, RUNNER)
    next_major(clone)
    path = clone.root / RUNNER
    document = json.loads(path.read_text())
    schema = document["$defs"][definition]
    for name in list(schema["properties"]):
        schema["properties"][f"new_{name}"] = schema["properties"].pop(name)
    schema["required"] = list(schema["properties"])
    path.write_text(json.dumps(document))

    assert command.main([]) == 1
    assert f"::error::{RUNNER}: {message}" in capsys.readouterr().out


def test_a_register_nobody_can_read_fails(clone: Git, capsys: Output):
    release(clone, "1.0")
    (clone.root / REGISTER).write_text("hauptversion = 0\n")

    assert command.main([]) == 1
    assert "::error::compatibility.toml: hauptversion" in capsys.readouterr().out


def test_a_new_contract_has_nothing_to_compare_with(clone: Git, capsys: Output):
    git(clone.root, "rm", "-q", "--cached", BROKER)
    git(clone.root, "commit", "-q", "-m", "Without a broker")
    release(clone, "1.0")

    assert command.main([]) == 0
    assert f"{BROKER}: new, nothing to compare with" in capsys.readouterr().out


def test_any_commit_may_be_the_base(clone: Git, capsys: Output):
    break_the_broker(clone)

    assert command.main(["--base", "HEAD"]) == 1
    assert f"{BROKER}: 1 to break HEAD" in capsys.readouterr().out
    assert command.main(["--base", "nowhere"]) == 1
    assert "::error::git rev-parse --verify failed" in capsys.readouterr().out


def test_a_check_that_cannot_run_fails(
    clone: Git, capsys: Output, monkeypatch: pytest.MonkeyPatch
):
    def missing(older: str, newer: str):
        raise ReleaseError("oasdiff is not installed")

    release(clone, "1.0")
    monkeypatch.setattr(rest, "differences", missing)

    assert command.main([]) == 1
    assert "::error::oasdiff is not installed" in capsys.readouterr().out

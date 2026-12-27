"""The runner's durable identity: made once, private, and never guessed."""

from __future__ import annotations

import json
import stat

import pytest

from src.services.runner_identity import load_lease_epoch


def test_the_first_start_makes_the_identity_and_every_other_finds_it(tmp_path) -> None:
    state = tmp_path / "state"
    epoch = load_lease_epoch(state)

    assert [load_lease_epoch(state) for _start in range(2)] == [epoch, epoch]
    path = state / "runner-identity.json"
    assert json.loads(path.read_text()) == {"schema": 1, "epoch": epoch}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_lease_epoch(tmp_path / "other") != epoch


def test_a_later_version_may_have_added_to_the_file(tmp_path) -> None:
    epoch = load_lease_epoch(tmp_path)
    path = tmp_path / "runner-identity.json"
    path.write_text(json.dumps({"schema": 1, "epoch": epoch, "name": "added"}))
    assert load_lease_epoch(tmp_path) == epoch


@pytest.mark.parametrize("content", ["", "[]", "{}", '{"epoch": 1}', '{"epoch": "x"}'])
def test_an_unreadable_identity_is_replaced_and_recognizes_nothing(
    tmp_path, content
) -> None:
    epoch = load_lease_epoch(tmp_path)
    (tmp_path / "runner-identity.json").write_text(content)

    replaced = load_lease_epoch(tmp_path)

    assert replaced != epoch
    assert load_lease_epoch(tmp_path) == replaced

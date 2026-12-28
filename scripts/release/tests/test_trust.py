"""Tests for the way of an installation past a replaced key, with real signatures."""

import pytest

from release import pointers
from release.tests.conftest import git
from release.tools import ReleaseError
from release.trust import Trust
from release.versions import required
from release.withdraw import withdraw


@pytest.fixture
def reserve(world):
    """Return the private key an installation knows besides the active one."""
    return (world.folder / "reserve.key").read_text()


@pytest.fixture
def rotated(world, reserve):
    """Replace the active key as release-keys/README.md says; the new one signs 1.2."""
    world.release("main")
    new = world.keys(active=False, new=True)["new"]
    world.release("main", key=reserve)
    world.release("main", key=new)
    return new


def trust(world, *names):
    releases = {
        required(name): world.project.github.published(required(name)) for name in names
    }
    return Trust(world.project, releases, world.project.git.released())


def test_an_installation_accepts_what_one_of_its_own_keys_signed(world, rotated):
    known = trust(world, "1.0", "1.1", "1.2")

    accepted = {
        (str(older), str(newer))
        for older in map(required, ("1.0", "1.1", "1.2"))
        for newer in map(required, ("1.0", "1.1", "1.2"))
        if known.accepts(older, newer)
    }

    # 1.0 was signed by a key that is gone, and lacks the one of 1.2.
    assert accepted == {
        *[("1.0", "1.0"), ("1.0", "1.1"), ("1.1", "1.1"), ("1.1", "1.2")],
        *[("1.2", "1.1"), ("1.2", "1.2")],
    }


def test_a_release_brings_a_key_the_one_before_lacks(world, rotated):
    known = trust(world, "1.0", "1.1", "1.2")

    assert known.bringing_keys(map(required, ("1.2", "1.0", "1.1"))) == {
        required("1.1")
    }
    # Without the release that did so first (withdrawn) the key is on no way: 1.0 does
    # not get to 1.2.
    assert known.bringing_keys(map(required, ("1.0", "1.2"))) == set()


def test_the_pointers_lead_over_the_release_with_the_new_key(world, rotated):
    assert world.pointer("main")["stops"] == ["1.1"]

    world.release("dev", key=rotated)

    assert world.pointer("dev")["version"] == "1.3-dev.1"
    assert world.pointer("dev")["stops"] == ["1.1"]


def test_without_a_replaced_key_no_signature_is_read(world):
    world.release("main")
    world.programs.failing = {"releases/assets": 99}

    assert trust(world, "1.0").accepts(required("1.0"), required("1.0"))


def test_replaced_keys_cost_a_signature_each_and_none_per_release(
    world, rotated, monkeypatch
):
    """Reading one takes two downloads, and the releases of main only get more."""
    world.release("main", key=rotated)
    world.keys(reserve=False, newer=True)
    for _ in range(3):
        world.release("main", key=rotated)
    newest = world.project.github.published(required("1.6"))
    assert newest is not None
    read: list[str] = []
    find_signer = Trust._find_signer

    def counted(self, version):
        read.append(str(version))
        return find_signer(self, version)

    monkeypatch.setattr(Trust, "_find_signer", counted)
    pointers.update(world.project, newest)

    # The two that brought a key, and the newest one.
    assert sorted(read) == ["1.1", "1.4", "1.6"]
    assert world.pointer("main")["stops"] == ["1.1"]


def test_a_key_the_installations_lack_signs_no_release(world):
    """The secret was replaced before a release brought the key along."""
    world.release("main")
    new = world.keys(new=True)["new"]

    with pytest.raises(
        ReleaseError, match=r"No installation of 1\.0 would accept 1\.1"
    ):
        world.release("main", key=new)
    assert list(world.visible()) == ["v1.0"]

    # With the old secret the same release brings the key; then it may sign.
    world.release("main")
    world.release("main", key=new)
    assert world.pointer("main")["version"] == "1.3"
    assert world.pointer("main")["stops"] == ["1.2"]


def test_a_key_that_only_one_channel_has_signs_nothing_on_the_other(world, reserve):
    world.release("dev")
    new = world.keys(new=True)["new"]
    world.release("dev", key=reserve)
    git(world.root, "rm", "-q", "release-keys/new.pem")
    world.release("main", key=reserve)
    git(world.root, "checkout", "-q", "HEAD~1", "--", "release-keys")

    with pytest.raises(ReleaseError, match=r"1\.0 does not contain the key"):
        world.release("dev", key=new)


def test_a_key_that_only_dev_brought_signs_nothing_on_main(world, reserve):
    """Installations of main never see the dev release that has it."""
    world.release("main")
    new = world.keys(active=False, new=True)["new"]
    world.release("dev", key=reserve)

    with pytest.raises(ReleaseError, match=r"1\.0 does not contain the key"):
        world.release("main", key=new)
    assert list(world.visible()) == ["v1.0", "v1.1-dev.1"]

    world.release("main", key=reserve)
    world.release("main", key=new)
    assert world.pointer("main")["stops"] == ["1.2"]


def test_withdrawing_the_release_with_the_new_key_names_who_is_stranded(
    world, rotated, reserve, capsys
):
    withdraw(world.project, required("1.1"), "Broken")

    assert "::warning::Installations of 1.1 and older cannot verify" not in (
        text := capsys.readouterr().out
    )
    assert "::warning::Installations of 1.0 and older cannot verify 1.2" in text

    # The way out the warning names.
    world.release("main", key=reserve)
    assert world.pointer("main")["stops"] == []


@pytest.mark.parametrize("newer", [False, True], ids=["at once", "a release later"])
def test_the_way_out_leads_past_what_the_stranded_cannot_verify(
    world, reserve, capsys, newer
):
    """dev.2 brought the new key along and is withdrawn; the key signed dev.3."""
    world.release("dev")
    new = world.keys(active=False, new=True)["new"]
    world.release("dev", key=reserve)
    world.release("dev", key=new)
    if newer:
        world.release("dev", key=new)
    withdraw(world.project, required("1.0-dev.2"), "Broken")
    assert "Installations of 1.0-dev.1 and older" in capsys.readouterr().out

    way_out = world.release("dev", key=reserve)
    assert world.pointer("dev")["stops"] == []
    world.release("dev", key=new)
    assert world.pointer("dev")["stops"] == [str(way_out)]
    assert "::warning::" not in capsys.readouterr().out


def test_a_release_no_key_of_its_own_signed_is_an_error(world):
    world.release("main")
    world.keys(active=False, new=True)
    commit = world.commit()
    git(world.origin, "update-ref", "refs/tags/v1.0", commit)

    broken = trust(world, "1.0")

    with pytest.raises(ReleaseError, match=r"None of the keys of 1\.0 signed it"):
        broken._signer(required("1.0"))


def test_a_release_without_its_tag_is_an_error(world):
    world.release("main")
    release = world.project.github.published(required("1.0"))
    assert release is not None

    with pytest.raises(ReleaseError, match=r"The tag of 1\.0 is gone"):
        Trust(world.project, {release.version: release}, {})

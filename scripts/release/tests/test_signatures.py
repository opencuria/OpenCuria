"""Tests for signing with throwaway keys."""

import base64

import pytest

from release.signatures import create_key, sign, signer, trusted_keys
from release.tools import ReleaseError
from repo_rules.repository import run_program


@pytest.fixture
def keys(tmp_path):
    """Create two trusted keys and return the repository and the private ones."""
    root = tmp_path / "repository"
    (root / "release-keys").mkdir(parents=True)
    for name in ("active", "reserve"):
        create_key(name, tmp_path / f"{name}.key", root)
    return root


@pytest.fixture
def document(tmp_path):
    path = tmp_path / "release.json"
    path.write_text('{"version": "1.43"}\n')
    return path


@pytest.mark.parametrize("name", ["active", "reserve"])
def test_any_trusted_key_signs(keys, document, tmp_path, name):
    signature = sign(
        document, (tmp_path / f"{name}.key").read_text(), trusted_keys(keys)
    )

    assert signature.name == "release.json.sig"
    assert len(base64.b64decode(signature.read_text())) == 64
    made_by = signer(document, signature, trusted_keys(keys))
    assert made_by == keys / f"release-keys/{name}.pem"
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "active.key",
        "release.json",
        "release.json.sig",
        "repository",
        "reserve.key",
    ]


def test_a_secret_without_its_last_line_break_works(keys, document, tmp_path):
    secret = (tmp_path / "active.key").read_text().strip()

    assert sign(document, secret, trusted_keys(keys)).is_file()


@pytest.mark.parametrize("change", ["document", "signature", "keys", "text", "size"])
def test_nothing_else_passes(keys, document, tmp_path, change):
    signature = sign(
        document, (tmp_path / "active.key").read_text(), trusted_keys(keys)
    )
    trusted = trusted_keys(keys)
    if change == "document":
        document.write_text('{"version": "1.44"}\n')
    elif change == "signature":
        raw = bytearray(base64.b64decode(signature.read_text()))
        raw[0] ^= 1
        signature.write_bytes(base64.b64encode(bytes(raw)))
    elif change == "keys":
        trusted = [keys / "release-keys/reserve.pem"]
    elif change == "text":
        signature.write_text("no base64!")
    else:
        signature.write_bytes(base64.b64encode(b"short"))

    assert signer(document, signature, trusted) is None


def test_a_key_nobody_trusts_or_that_is_none_fails_the_release(
    keys, document, tmp_path
):
    stranger = tmp_path / "elsewhere"
    (stranger / "release-keys").mkdir(parents=True)
    create_key("other", tmp_path / "other.key", stranger)

    with pytest.raises(ReleaseError, match="is not an Ed25519 key whose public key"):
        sign(document, (tmp_path / "other.key").read_text(), trusted_keys(keys))
    with pytest.raises(ReleaseError) as problem:
        sign(document, "my secret text", trusted_keys(keys))
    assert "my secret text" not in str(problem.value)


def test_a_new_private_key_is_readable_by_its_owner_only(keys, tmp_path):
    private_key = tmp_path / "active.key"

    assert private_key.stat().st_mode & 0o777 == 0o600
    public = (keys / "release-keys/active.pem").read_text()
    assert public.startswith("-----BEGIN PUBLIC KEY-----")
    argv = ["openssl", "pkey", "-pubin", "-noout", "-text"]
    assert b"ED25519" in run_program(argv, stdin=public.encode()).stdout


def test_a_private_key_never_gets_into_the_repository(keys):
    with pytest.raises(ReleaseError, match="must not be inside the repository"):
        create_key("new", keys / "new.key", keys)

    assert [path.name for path in trusted_keys(keys)] == ["active.pem", "reserve.pem"]


def test_no_key_is_ever_overwritten(keys, tmp_path):
    before = (tmp_path / "active.key").read_text()

    with pytest.raises(ReleaseError, match="exists already"):
        create_key("new", tmp_path / "active.key", keys)
    with pytest.raises(ReleaseError, match="exists already"):
        create_key("active", tmp_path / "new.key", keys)
    assert (tmp_path / "active.key").read_text() == before
    assert not (tmp_path / "new.key").exists()

"""Tests for common utility helpers."""

from __future__ import annotations

import re

import pytest
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_ssh_private_key,
)

from common.utils import (
    decrypt_value,
    encrypt_value,
    generate_api_token,
    generate_ssh_keypair,
    generate_uuid,
    hash_token,
    verify_token,
)

#: sha256(b"kai_example") as lowercase hex.
HASH_OF_EXAMPLE = "12a2bdac8655732e6b90ffdc21fbf451c199a41c16a2d3ad6778048c40c9f41b"


def test_encrypt_decrypt_round_trips_with_the_configured_key(settings) -> None:
    """Values round-trip with ``settings.CREDENTIAL_ENCRYPTION_KEY``."""
    settings.CREDENTIAL_ENCRYPTION_KEY = Fernet.generate_key().decode()

    ciphertext = encrypt_value("secret-token")

    assert ciphertext != "secret-token"
    assert decrypt_value(ciphertext) == "secret-token"


def test_ciphertext_of_another_key_is_rejected(settings) -> None:
    """A value encrypted with one key never decrypts with another."""
    settings.CREDENTIAL_ENCRYPTION_KEY = Fernet.generate_key().decode()
    ciphertext = encrypt_value("secret-token")
    settings.CREDENTIAL_ENCRYPTION_KEY = Fernet.generate_key().decode()

    with pytest.raises(InvalidToken):
        decrypt_value(ciphertext)


def test_api_tokens_carry_48_random_bytes_url_safe() -> None:
    tokens = {generate_api_token() for _ in range(3)}

    assert len(tokens) == 3
    for token in tokens:
        assert re.fullmatch(r"[A-Za-z0-9_-]{64}", token)


def test_tokens_are_stored_as_their_sha256_hex_digest() -> None:
    """Stored hashes must stay valid across releases."""
    assert hash_token("kai_example") == HASH_OF_EXAMPLE


def test_verify_token_accepts_only_the_hashed_token() -> None:
    assert verify_token("kai_example", HASH_OF_EXAMPLE)
    assert not verify_token("kai_other", HASH_OF_EXAMPLE)
    assert not verify_token("kai_example", HASH_OF_EXAMPLE.upper())


def test_ssh_keypairs_are_fresh_unencrypted_ed25519_keys() -> None:
    private_pem, public_openssh = generate_ssh_keypair()

    assert private_pem.startswith("-----BEGIN OPENSSH PRIVATE KEY-----\n")
    key = load_ssh_private_key(private_pem.encode(), password=None)
    assert isinstance(key, Ed25519PrivateKey)
    expected = key.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
    assert public_openssh == expected.decode()
    assert public_openssh.startswith("ssh-ed25519 ")
    assert generate_ssh_keypair()[1] != public_openssh


def test_generated_uuids_are_random_version_4() -> None:
    first, second = generate_uuid(), generate_uuid()

    assert first.version == second.version == 4
    assert first != second

"""Tests for common utility helpers."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet, InvalidToken

from common.utils import decrypt_value, encrypt_value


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

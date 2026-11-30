"""
Shared utility functions for opencuria backend.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid

from cryptography.fernet import Fernet


def generate_uuid() -> uuid.UUID:
    """Generate a new UUID4."""
    return uuid.uuid4()


def generate_api_token() -> str:
    """Generate a cryptographically secure API token."""
    return secrets.token_urlsafe(48)


def hash_token(token: str) -> str:
    """Hash an API token for secure storage using SHA-256."""
    return hashlib.sha256(token.encode()).hexdigest()


def verify_token(token: str, token_hash: str) -> bool:
    """Verify a plaintext token against its hash."""
    return secrets.compare_digest(hash_token(token), token_hash)


# ---------------------------------------------------------------------------
# Credential encryption (Fernet)
# ---------------------------------------------------------------------------


def _get_fernet() -> Fernet:
    """Return a Fernet instance for ``settings.CREDENTIAL_ENCRYPTION_KEY``."""
    from django.conf import settings

    return Fernet(settings.CREDENTIAL_ENCRYPTION_KEY)


def encrypt_value(plaintext: str) -> str:
    """Encrypt a plaintext string and return the Fernet ciphertext as UTF-8."""
    f = _get_fernet()
    return f.encrypt(plaintext.encode()).decode()


def decrypt_value(ciphertext: str) -> str:
    """Decrypt a Fernet ciphertext string and return the plaintext."""
    f = _get_fernet()
    return f.decrypt(ciphertext.encode()).decode()


# ---------------------------------------------------------------------------
# SSH key generation
# ---------------------------------------------------------------------------


def generate_ssh_keypair() -> tuple[str, str]:
    """Generate an Ed25519 SSH keypair.

    Returns:
        A tuple of ``(private_key_pem, public_key_openssh)`` where
        ``private_key_pem`` is the PEM-encoded private key and
        ``public_key_openssh`` is the public key in OpenSSH format.
    """
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
    )
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        NoEncryption,
        PrivateFormat,
        PublicFormat,
    )

    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=Encoding.PEM,
        format=PrivateFormat.OpenSSH,
        encryption_algorithm=NoEncryption(),
    ).decode()
    public_openssh = (
        private_key.public_key()
        .public_bytes(
            encoding=Encoding.OpenSSH,
            format=PublicFormat.OpenSSH,
        )
        .decode()
    )

    return private_pem, public_openssh

"""This server's VAPID identity (RFC 8292), the key the push proxy knows it by.

The P-256 key is derived from DJANGO_SECRET_KEY, so API and execution
processes share it without extra state and it survives restarts. The proxy
binds every device handle to this key. Changing the secret key therefore
changes the identity: the proxy answers 410 for every stored handle, the
backend drops those handles, and apps register again on their next start or
foreground because the server key in the capabilities changed.
SECRET_KEY_FALLBACKS are not consulted; a handle belongs to exactly one key.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .encryption import b64url_encode

# Order of the P-256 group.
_P256_ORDER = int(
    "FFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551", 16
)
# HKDF info label: separates this key from every other use of the secret key.
_IDENTITY_INFO = b"opencuria push proxy vapid key v1"
#: Validity of one token; RFC 8292 and the proxy allow at most 24 hours.
TOKEN_LIFETIME = 12 * 60 * 60


@dataclass(frozen=True)
class ServerIdentity:
    """A P-256 key pair; ``public_key`` is its uncompressed point, base64url."""

    private_key: ec.EllipticCurvePrivateKey
    public_key: str

    def authorization(self, audience: str, now: int | None = None) -> tuple[str, int]:
        """Return a ``vapid t=…, k=…`` Authorization header and its expiry.

        RFC 8292 recommends a ``sub`` contact claim. It is left out on purpose:
        the proxy does not require it and knows servers by key and IP address
        only, so it gets no operator contact.
        """
        expires = int(time.time() if now is None else now) + TOKEN_LIFETIME
        token = jwt.encode(
            {"aud": audience, "exp": expires}, self.private_key, algorithm="ES256"
        )
        return f"vapid t={token}, k={self.public_key}", expires


def derive_identity(secret_key: str) -> ServerIdentity:
    """Derive the same identity from the same secret key, in every process."""
    # 48 bytes reduced modulo the group order keep the bias negligible
    # (FIPS 186-5 A.2.1).
    seed = HKDF(
        algorithm=hashes.SHA256(), length=48, salt=None, info=_IDENTITY_INFO
    ).derive(secret_key.encode())
    scalar = int.from_bytes(seed, "big") % (_P256_ORDER - 1) + 1
    private_key = ec.derive_private_key(scalar, ec.SECP256R1())
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return ServerIdentity(private_key=private_key, public_key=b64url_encode(public_key))

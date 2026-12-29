"""Website logins: validation, encrypted material, TOTP codes and usage log.

A website login is filled into the workspace browser by the backend only
(``browser_login``); it is never written into a workspace. Its user name
and allowed origins are plain columns, its password and TOTP seed one
Fernet-encrypted JSON object, decrypted only when a login is filled.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import struct
import uuid
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from apps.accounts.models import User
from apps.credentials.domain import CredentialUse, WebsiteLoginInput
from apps.credentials.enums import CredentialType
from apps.credentials.models import Credential, CredentialUsage
from apps.credentials.repositories.credentials import CredentialRepository
from apps.credentials.repositories.usage import CredentialUsageRepository
from common.utils import decrypt_value, encrypt_value

#: Most origins one login may be filled on.
MAX_ORIGINS = 20
#: Most usage rows one listing returns.
USAGE_LIMIT = 100
_TOTP_STEP = 30
_TOTP_DIGITS = 6


def normalize_origin(raw: str) -> str:
    """Return the exact https origin of *raw* (``https://host[:port]``).

    Raises:
        ValueError: *raw* is no bare https origin.
    """
    text = (raw or "").strip()
    parts = urlsplit(text)
    if parts.scheme.lower() != "https":
        raise ValueError(f"Origin '{text}' must start with https://")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"Origin '{text}' must not contain credentials")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ValueError(f"Enter only the origin, e.g. https://example.com: '{text}'")
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Origin '{text}' has an invalid port") from exc
    if not host:
        raise ValueError(f"Origin '{text}' has no host")
    return f"https://{_ascii_host(host, text)}" + (
        f":{port}" if port not in {None, 443} else ""
    )


def _ascii_host(host: str, text: str) -> str:
    """Return the host as the browser reports it: punycode, IPv6 bracketed."""
    try:
        return f"[{ipaddress.IPv6Address(host).compressed}]"
    except ValueError:
        pass
    try:
        return host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError(f"Origin '{text}' has an invalid host") from exc


def normalize_origins(raw: tuple[str, ...] | list[str]) -> list[str]:
    """Normalize and deduplicate origins, keeping their order.

    Raises:
        ValueError: None given, too many, or one is invalid.
    """
    origins = list(dict.fromkeys(normalize_origin(value) for value in raw))
    if not origins:
        raise ValueError("A website login needs at least one allowed origin")
    if len(origins) > MAX_ORIGINS:
        raise ValueError(f"A website login allows at most {MAX_ORIGINS} origins")
    return origins


def normalize_totp_seed(raw: str) -> str:
    """Return the base32 seed of a TOTP secret or ``otpauth://totp`` URI.

    Only the common parameters are supported: SHA1, 6 digits, 30 seconds.

    Raises:
        ValueError: The seed is not valid base32 or uses other parameters.
    """
    text = (raw or "").strip()
    if text.lower().startswith("otpauth://"):
        text = _seed_of_uri(text)
    seed = "".join(text.split()).replace("-", "").upper().rstrip("=")
    try:
        key = base64.b32decode(seed + "=" * (-len(seed) % 8))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("The TOTP seed is not valid base32") from exc
    if len(key) < 10:
        raise ValueError("The TOTP seed is too short")
    return seed


def _seed_of_uri(uri: str) -> str:
    parts = urlsplit(uri)
    if parts.netloc.lower() != "totp":
        raise ValueError("Only otpauth://totp URIs are supported")
    query = {key.lower(): values[-1] for key, values in parse_qs(parts.query).items()}
    if (
        query.get("algorithm", "SHA1").upper() != "SHA1"
        or query.get("digits", str(_TOTP_DIGITS)) != str(_TOTP_DIGITS)
        or query.get("period", str(_TOTP_STEP)) != str(_TOTP_STEP)
    ):
        raise ValueError("Only SHA1 TOTP with 6 digits every 30 seconds is supported")
    return query.get("secret", "")


def totp_code(seed: str, at: float) -> str:
    """Return the RFC 6238 code (SHA1, 6 digits, 30 s) of *seed* at *at*."""
    key = base64.b32decode(seed + "=" * (-len(seed) % 8))
    digest = hmac.new(
        key, struct.pack(">Q", int(at // _TOTP_STEP)), hashlib.sha1
    ).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**_TOTP_DIGITS).zfill(_TOTP_DIGITS)


@dataclass(frozen=True)
class _Secret:
    """The encrypted part of a website login."""

    password: str
    totp_seed: str = ""

    def encrypt(self) -> str:
        return encrypt_value(
            json.dumps({"password": self.password, "totp_seed": self.totp_seed})
        )

    @classmethod
    def decrypt(cls, credential: Credential) -> _Secret:
        data: object = json.loads(decrypt_value(credential.encrypted_value))
        if not isinstance(data, dict):
            raise TypeError("Website login value is malformed")
        password = data.get("password")
        seed = data.get("totp_seed", "")
        if not isinstance(password, str) or not isinstance(seed, str):
            raise TypeError("Website login value is malformed")
        return cls(password=password, totp_seed=seed)


@dataclass(frozen=True)
class WebsiteLoginMaterial:
    """The validated columns of a website login to store."""

    username: str
    allowed_origins: list[str]
    encrypted_value: str


@dataclass(frozen=True)
class UnlockedLogin:
    """Decrypted values to fill now; never logged, returned or persisted."""

    username: str
    password: str
    totp_code: str

    @property
    def secrets(self) -> list[str]:
        """The values transcripts must never show."""
        return [value for value in (self.password, self.totp_code) if value]


def _username(raw: str | None) -> str:
    username = (raw or "").strip()
    if len(username) > 1024:
        raise ValueError("The user name is too long")
    return username


def new_material(login: WebsiteLoginInput) -> WebsiteLoginMaterial:
    """Validate a new website login and encrypt its secret part.

    Raises:
        ValueError: Password missing, or a field is invalid.
    """
    if not login.password:
        raise ValueError("A website login needs a password")
    seed = normalize_totp_seed(login.totp_seed) if login.totp_seed else ""
    return WebsiteLoginMaterial(
        username=_username(login.username),
        allowed_origins=normalize_origins(login.allowed_origins or ()),
        encrypted_value=_Secret(login.password, seed).encrypt(),
    )


def changed_material(
    credential: Credential, login: WebsiteLoginInput
) -> WebsiteLoginMaterial:
    """Apply a change to a stored website login; None fields are kept.

    Raises:
        ValueError: A changed field is invalid.
    """
    secret = _Secret.decrypt(credential)
    if login.password is not None or login.totp_seed is not None:
        secret = _Secret(
            password=login.password or secret.password,
            totp_seed=(
                secret.totp_seed
                if login.totp_seed is None
                else normalize_totp_seed(login.totp_seed)
                if login.totp_seed
                else ""
            ),
        )
    return WebsiteLoginMaterial(
        username=(
            credential.username if login.username is None else _username(login.username)
        ),
        allowed_origins=(
            list(credential.allowed_origins)
            if login.allowed_origins is None
            else normalize_origins(login.allowed_origins)
        ),
        encrypted_value=secret.encrypt(),
    )


def is_website_login(credential: Credential) -> bool:
    """Whether *credential* is a website login."""
    return credential.service.credential_type == CredentialType.WEBSITE_LOGIN.value


class WebsiteLoginSvc:
    """Use of website logins by the harness and their usage log."""

    def __init__(self) -> None:
        self.credentials = CredentialRepository
        self.usages = CredentialUsageRepository

    @staticmethod
    def unlock(credential: Credential, *, at: float) -> UnlockedLogin:
        """Decrypt a login for filling; the TOTP code is the one at *at*."""
        secret = _Secret.decrypt(credential)
        return UnlockedLogin(
            username=credential.username,
            password=secret.password,
            totp_code=totp_code(secret.totp_seed, at) if secret.totp_seed else "",
        )

    def record(self, use: CredentialUse) -> CredentialUsage:
        """Append one use to the credential's usage log."""
        return self.usages.create(use)

    def fill_marker(self, workspace_id: uuid.UUID) -> tuple[int, float]:
        """Return a value that changes whenever a workspace gets a new fill."""
        count, latest = self.usages.fill_marker(workspace_id)
        return count, latest.timestamp() if latest else 0.0

    def workspace_secrets(self, workspace_id: uuid.UUID) -> list[str]:
        """Return every value logins put into a workspace's browser.

        All chats share the workspace browser, so its fills are redacted
        everywhere. TOTP codes of the step before, at and after each fill are
        included: a field may keep showing the code that was filled.
        """
        secrets: set[str] = set()
        for credential, used_at in self.usages.filled_in_workspace(workspace_id):
            secret = _Secret.decrypt(credential)
            secrets.add(secret.password)
            if secret.totp_seed:
                moment = used_at.timestamp()
                secrets.update(
                    totp_code(secret.totp_seed, moment + shift * _TOTP_STEP)
                    for shift in (-1, 0, 1)
                )
        return sorted(value for value in secrets if value)

    def usage(
        self, credential: Credential, *, user: User, can_see_all: bool
    ) -> list[CredentialUsage]:
        """Return the usage log of a credential the caller may see.

        Personal credentials show all uses to their owner; organization
        credentials show all to admins (*can_see_all*), else one's own.
        """
        return self.usages.list_for_credential(
            credential.id,
            user_id=None if can_see_all else user.id,
            limit=USAGE_LIMIT,
        )


__all__ = [
    "UnlockedLogin",
    "WebsiteLoginMaterial",
    "WebsiteLoginSvc",
    "changed_material",
    "is_website_login",
    "new_material",
    "normalize_origin",
    "normalize_origins",
    "normalize_totp_seed",
    "totp_code",
]

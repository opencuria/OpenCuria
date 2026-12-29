"""Which stored login may fill a tab: website logins and test logins.

Website logins (credentials) fill their allowed https origins only and are
decrypted only for a fill. Test logins (``local_logins``) fill only the local
origin they name; forms there may submit to any local origin of the
workspace (an app's API usually runs on another port).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from apps.credentials.models import Credential
from apps.credentials.services.website_logins import WebsiteLoginSvc

from .local_logins import TestLogin, is_local_origin, same_local_origin
from .login import FieldKind, FillScope


def website_scope(credential: Credential) -> FillScope:
    """Where a website login may go: its allowed https origins, nowhere else."""
    allowed = frozenset(
        origin for origin in credential.allowed_origins if origin.startswith("https://")
    )
    return FillScope(pages=allowed, action_allowed=allowed.__contains__)


def local_login_scope(login: TestLogin, origin: str) -> FillScope:
    """Where a test login may go: the tab's local *origin* if it is the login's."""
    pages = frozenset({origin}) if same_local_origin(login, origin) else frozenset()
    return FillScope(pages=pages, action_allowed=is_local_origin)


def website_values(credential: Credential) -> Mapping[FieldKind, str]:
    """Decrypt a website login for a fill now (with the current TOTP code)."""
    unlocked = WebsiteLoginSvc.unlock(credential, at=time.time())
    return {
        "username": unlocked.username,
        "password": unlocked.password,
        "totp": unlocked.totp_code,
    }


def local_login_values(login: TestLogin) -> Callable[[], Mapping[FieldKind, str]]:
    """Return the values of a test login (no one-time codes)."""
    return lambda: {"username": login.username, "password": login.password}


@dataclass(frozen=True)
class TabLogins:
    """The logins that could fill one tab, website logins first."""

    origin: str
    website: Sequence[Credential]
    test: Sequence[TestLogin]

    @classmethod
    def of(
        cls, origin: str, website: Iterable[Credential], test: Iterable[TestLogin]
    ) -> TabLogins:
        """Keep the website and test logins whose origins fit *origin*."""
        return cls(
            origin=origin,
            website=[c for c in website if origin in c.allowed_origins],
            test=[login for login in test if same_local_origin(login, origin)],
        )

    @property
    def names(self) -> list[str]:
        """The names of every fitting login."""
        return [c.name for c in self.website] + [login.name for login in self.test]

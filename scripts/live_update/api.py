"""The REST API, used as the web app does: signed in, and patient with a restart."""

from __future__ import annotations

import http.client
import json
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from live_update.tools import CLOCK, CheckError

Json = dict[str, object]

#: How long the clients of OpenCuria send a message again (packages/client/src/repeat.ts).
_PATIENCE = 90
_PAUSES = (0.5, 1, 2, 4, 8)
#: Seconds the longest request may take.
_LIMIT = 60


class RefusedError(CheckError):
    """An answer that is no success."""

    def __init__(self, method: str, path: str, status: int, body: str) -> None:
        super().__init__(f"{method} {path} was answered with {status}: {body[:500]}")
        self.status = status


@dataclass(frozen=True)
class Try:
    """One attempt at a request, and what became of it."""

    at: float
    method: str
    path: str
    seconds: float
    #: 0: there was no answer.
    status: int
    error: str = ""


@dataclass
class Account:
    """Who asks: the tokens of a login, which others may renew meanwhile."""

    email: str
    password: str
    access: str = ""
    refresh: str = ""
    organization: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)


class Api:
    """Requests to one installation, all of which are remembered."""

    def __init__(self, host: str, port: int, account: Account) -> None:
        self.host, self.port, self.account = host, port, account
        #: Every attempt; the checks look for failures and the longest one.
        self.tries: list[Try] = []

    def once(self, method: str, path: str, body: object = None) -> tuple[int, bytes]:
        """Send a request once and return status and body.

        Raises:
            OSError: There was no answer.
            HTTPException: There was no complete one.
        """
        began = time.monotonic()
        headers = {"content-type": "application/json", "accept-encoding": "identity"}
        if self.account.access:
            headers["authorization"] = f"Bearer {self.account.access}"
        if self.account.organization:
            headers["x-organization-id"] = self.account.organization
        data = None if body is None else json.dumps(body).encode()
        connection = http.client.HTTPConnection(self.host, self.port, timeout=_LIMIT)
        status, error = 0, ""
        try:
            connection.request(method, path, data, headers)
            answer = connection.getresponse()
            content = answer.read()
            status = answer.status
        except (OSError, http.client.HTTPException) as problem:
            error = f"{type(problem).__name__}: {problem}"
            raise
        finally:
            connection.close()
            seconds = time.monotonic() - began
            self.tries.append(Try(time.time(), method, path, seconds, status, error))
        return status, content

    def _signed_in(self, method: str, path: str, body: object) -> tuple[int, bytes]:
        """Send a request, once more with a new token when the old one is over."""
        used = self.account.access
        status, content = self.once(method, path, body)
        if status != 401 or not self.account.refresh:
            return status, content
        with self.account.lock:
            if self.account.access == used:
                self._renew()
        return self.once(method, path, body)

    def _renew(self) -> None:
        self._sign_in("/api/v1/auth/refresh/", {"refresh_token": self.account.refresh})

    def _sign_in(self, path: str, body: Json) -> None:
        status, content = self.once("POST", path, body)
        if status != 200:
            raise RefusedError("POST", path, status, "")
        tokens = cast("Mapping[str, str]", json.loads(content))
        self.account.access = tokens["access_token"]
        self.account.refresh = tokens["refresh_token"]

    def sign_in(self) -> None:
        """Get tokens for the password."""
        account = self.account
        login: Json = {"email": account.email, "password": account.password}
        self._sign_in("/api/v1/auth/login/", login)

    def call(self, method: str, path: str, body: object = None) -> object:
        """Send a request once and return what the answer holds.

        Raises:
            RefusedError: The answer is no success.
        """
        status, content = self._signed_in(method, f"/api/v1{path}", body)
        if not 200 <= status < 300:
            raise RefusedError(method, path, status, content.decode("utf-8", "replace"))
        return json.loads(content) if content else None

    def get(self, path: str) -> Json:
        """Read an object; without an answer again, as the apps do."""
        return cast("Json", self._again("GET", path, None))

    def rows(self, path: str) -> list[Json]:
        """Read a list; without an answer again, as the apps do."""
        return cast("list[Json]", self._again("GET", path, None))

    def post(self, path: str, body: Mapping[str, object] | None = None) -> Json:
        """Change something; only for what may arrive twice."""
        return cast("Json", self._again("POST", path, body or {}))

    def _again(self, method: str, path: str, body: object) -> object:
        """Send a request until it is answered; a restarting server gives none."""
        deadline = time.monotonic() + _PATIENCE
        number = 0
        while True:
            try:
                return self.call(method, path, body)
            except (OSError, http.client.HTTPException) as problem:
                if time.monotonic() >= deadline:
                    raise CheckError(
                        f"{method} {path} had no answer: {problem}"
                    ) from None
            except RefusedError as answer:
                if answer.status not in (502, 503, 504) or time.monotonic() >= deadline:
                    raise
            CLOCK.wait(_PAUSES[min(number, len(_PAUSES) - 1)])
            number += 1

"""The runner token never travels to a remote backend over plain HTTP."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.config import RunnerSettings


@pytest.mark.parametrize(
    "url",
    [
        "https://opencuria.example.com",
        "wss://opencuria.example.com:8443",
        "http://127.0.0.1:8000",
        "ws://localhost:8000",
        "http://[::1]:8000",
    ],
)
def test_secure_or_loopback_backend_urls_are_accepted(url: str) -> None:
    assert RunnerSettings(backend_url=url).backend_url == url


@pytest.mark.parametrize(
    "url",
    ["http://opencuria.example.com", "ws://10.0.0.5:8000", "http://127.0.0.1.nip.io"],
)
def test_plain_remote_backend_urls_need_the_explicit_flag(url: str) -> None:
    with pytest.raises(ValidationError, match="RUNNER_ALLOW_INSECURE_BACKEND"):
        RunnerSettings(backend_url=url)
    allowed = RunnerSettings(backend_url=url, allow_insecure_backend=True)
    assert allowed.backend_url == url


@pytest.mark.parametrize("url", ["ftp://example.com", "example.com", "https://"])
def test_malformed_backend_urls_are_rejected(url: str) -> None:
    with pytest.raises(ValidationError, match="https:// or wss://"):
        RunnerSettings(backend_url=url, allow_insecure_backend=True)


def test_environment_flag_enables_a_plain_remote_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RUNNER_BACKEND_URL", "http://cp.internal:8000")
    with pytest.raises(ValidationError):
        RunnerSettings()
    monkeypatch.setenv("RUNNER_ALLOW_INSECURE_BACKEND", "true")
    assert RunnerSettings().allow_insecure_backend is True

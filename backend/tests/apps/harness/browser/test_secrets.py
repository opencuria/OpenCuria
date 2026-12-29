"""Run secrets: values filled into the workspace browser, reloaded after fills."""

from __future__ import annotations

import uuid

import pytest

from apps.credentials.services import website_logins
from apps.harness.browser.secrets import WorkspaceLoginSecrets


class Logins:
    """Stands in for the usage log of one workspace."""

    def __init__(self) -> None:
        self.marker: tuple[int, float] = (0, 0.0)
        self.values: list[str] = []
        self.loads = 0

    def fill_marker(self, _workspace_id: uuid.UUID) -> tuple[int, float]:
        return self.marker

    def workspace_secrets(self, _workspace_id: uuid.UUID) -> list[str]:
        self.loads += 1
        return list(self.values)


@pytest.fixture
def logins(monkeypatch: pytest.MonkeyPatch) -> Logins:
    fake = Logins()
    monkeypatch.setattr(
        website_logins.WebsiteLoginSvc, "fill_marker", lambda _s, w: fake.fill_marker(w)
    )
    monkeypatch.setattr(
        website_logins.WebsiteLoginSvc,
        "workspace_secrets",
        lambda _s, w: fake.workspace_secrets(w),
    )
    return fake


async def test_reloads_only_after_a_new_fill_and_keeps_added_values(logins: Logins):
    source = WorkspaceLoginSecrets(uuid.uuid4())

    assert await source() == ()
    assert await source() == ()
    assert logins.loads == 1
    logins.values = ["hunter2"]
    logins.marker = (1, 5.0)
    source.add(["", "123456"])

    assert sorted(await source()) == ["123456", "hunter2"]
    assert logins.loads == 2

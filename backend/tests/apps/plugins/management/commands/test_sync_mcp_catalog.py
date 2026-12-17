"""``manage.py sync_mcp_catalog``: sync the lock, or check it offline."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.plugins.management.commands import sync_mcp_catalog
from apps.plugins.services.catalog_lock import LockedIcon, LockedServer
from apps.plugins.services.catalog_sync import SyncResult
from apps.plugins.services.registry import RegistryUnavailableError


def test_check_passes_on_the_checked_in_lock():
    out = StringIO()
    call_command("sync_mcp_catalog", "--check", stdout=out)
    assert "up to date" in out.getvalue()


def test_check_lists_what_is_out_of_date(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        sync_mcp_catalog, "check_catalog", lambda: ["a is stale", "b is missing"]
    )
    with pytest.raises(
        CommandError, match="out of date:\n- a is stale\n- b is missing"
    ):
        call_command("sync_mcp_catalog", "--check")


def test_sync_reports_each_entry(monkeypatch: pytest.MonkeyPatch):
    icon = LockedIcon("a.svg", "image/svg+xml", "0" * 64, "simple-icons:a")
    result = SyncResult(
        entries={
            "b/b": LockedServer("b/b", "2", {}, "oauth"),
            "a/a": LockedServer("a/a", "1", {}, icon=icon),
        }
    )
    monkeypatch.setattr(sync_mcp_catalog, "sync_catalog", lambda: result)
    out = StringIO()

    call_command("sync_mcp_catalog", stdout=out)

    assert out.getvalue().splitlines() == [
        "a/a 1: auth none, icon simple-icons:a",
        "b/b 2: auth oauth, icon letter avatar",
    ]


def test_sync_failures_become_command_errors(monkeypatch: pytest.MonkeyPatch):
    def unreachable() -> SyncResult:
        raise RegistryUnavailableError("The MCP Registry is unreachable")

    monkeypatch.setattr(sync_mcp_catalog, "sync_catalog", unreachable)
    with pytest.raises(CommandError, match="unreachable"):
        call_command("sync_mcp_catalog")

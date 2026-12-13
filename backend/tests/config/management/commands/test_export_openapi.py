"""Tests for writing and checking the committed OpenAPI contract."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from config.openapi import REGENERATE_COMMAND, render_contract
from config.urls import api


@pytest.fixture(scope="module")
def document() -> str:
    """The live rendering of the API's OpenAPI document."""
    return render_contract(api)


def test_export_writes_the_rendered_document(tmp_path: Path, document: str) -> None:
    """The output is the deterministic rendering; missing folders are created."""
    output = tmp_path / "contracts" / "openapi.json"
    stdout = StringIO()

    call_command("export_openapi", output=output, stdout=stdout)

    assert output.read_text(encoding="utf-8") == document
    assert stdout.getvalue().strip() == f"Wrote {output}"


def test_check_accepts_a_current_file_without_writing(
    tmp_path: Path, document: str
) -> None:
    """A current contract passes the check and is left untouched."""
    output = tmp_path / "openapi.json"
    output.write_text(document, encoding="utf-8")
    before = output.stat().st_mtime_ns
    stdout = StringIO()

    call_command("export_openapi", "--check", output=output, stdout=stdout)

    assert output.stat().st_mtime_ns == before
    assert stdout.getvalue() == ""


@pytest.mark.parametrize("stale", ["{}\n", None])
def test_check_fails_on_a_stale_or_missing_file(
    tmp_path: Path, stale: str | None
) -> None:
    """A drifted or absent contract fails and names the command to fix it."""
    output = tmp_path / "openapi.json"
    if stale is not None:
        output.write_text(stale, encoding="utf-8")

    with pytest.raises(CommandError) as raised:
        call_command("export_openapi", "--check", output=output)

    assert str(raised.value) == f"{output} is out of date; run `{REGENERATE_COMMAND}`."
    if stale is None:
        assert not output.exists()
    else:
        assert output.read_text(encoding="utf-8") == stale

"""The relay's container image: what the Dockerfile ships of the project.

A whole-project test (it reads the build files, not a module), so it stays out
of the mutation test selection, whose copy of the project has no build files.
"""

from __future__ import annotations

from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]


def test_the_contract_generator_is_left_out_of_the_image():
    """The image carries the request handling, not the contract tool."""
    ignored = (PROJECT / ".dockerignore").read_text().splitlines()

    assert "push_proxy/contract.py" in ignored
    assert "COPY push_proxy ./push_proxy" in (PROJECT / "Dockerfile").read_text()

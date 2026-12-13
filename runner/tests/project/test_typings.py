"""The local stubs (typings/) match the libraries they stand in for.

Pyright trusts a stub over the library, so a stub parameter, default or name
the library does not have would hide a real error (repo_rules.stub_signatures).
"""

from pathlib import Path

from repo_rules.stub_signatures import problems

TYPINGS = Path(__file__).resolve().parents[2] / "typings"


def test_every_stub_matches_the_installed_library():
    found = problems(TYPINGS)

    assert not found, "\n" + "\n".join(found)

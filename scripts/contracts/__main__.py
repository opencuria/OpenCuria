"""Compare every contract with the last release of main.

``cd scripts && python3 -m contracts`` fails for a change an installation of that
release cannot live with. A new major version still updates that release, so it may
only drop what an entry of the release's ``compatibility.toml`` announced for it
(``contract``), and never what stays the same forever. ``--base <revision>`` compares
with any other commit. It needs oasdiff (pinned in ``.github/actions/oasdiff``).
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from typing import cast

from contracts import rest
from contracts.accepts import Side
from contracts.compare import CONTRACTS, concerns, differences
from release.bases import NO_BASE, Base, last_release
from release.git import Git
from release.tools import ReleaseError, error, notice, say
from repo_rules.compatibility import RegisterError, parse_register
from repo_rules.word_ban import REGISTER


def _compare(git: Git, commit: str, names: tuple[str, str]) -> dict[str, list[str]]:
    """Return what breaks, by contract file."""
    found: dict[str, list[str]] = {}
    files = [contract.path for contract in CONTRACTS]
    for path, contract in zip([rest.PATH, *files], [None, *CONTRACTS], strict=True):
        before = git.read(commit, path)
        if before is None:
            say(f"{path}: new, nothing to compare with")
            continue
        now = (git.root / path).read_text(encoding="utf-8")
        if contract is None:
            found[path] = rest.differences(before, now)
            continue
        older, newer = (
            Side(name, json.loads(text))
            for name, text in zip(names, (before, now), strict=True)
        )
        found[path] = differences(contract, older, newer)
    return found


def _ended(git: Git, base: Base) -> list[str]:
    """Return the parts of the contracts that end with this major version."""
    major = parse_register((git.root / REGISTER).read_text(encoding="utf-8")).major
    if base.version.major == major:
        return []
    # This register lacks the entries that expired; the release still has them.
    before = parse_register(git.read(base.commit, REGISTER) or "")
    expired = [entry for entry in before.entries if entry.removed_in <= major]
    return [part for entry in expired for part in entry.contract_parts]


def compare(git: Git, revision: str | None) -> int:
    """Compare with *revision*, else with the last release; 1 when something breaks."""
    ended: list[str] = []
    if revision is None:
        base = last_release(git)
        if base is None:
            notice(f"{NO_BASE}: every contract passes")
            return 0
        ended = _ended(git, base)
        commit, name = base.commit, str(base.version)
    else:
        commit, name = git.commit(revision), revision
    forever = {contract.path: contract.forever for contract in CONTRACTS}
    failed = False
    for path, findings in _compare(git, commit, (name, "this change")).items():
        say(f"{path}: {len(findings) or 'nothing'} to break {name}")
        for finding in findings:
            line = f"{path}: {finding}"
            stays = any(concerns(finding, part) for part in forever.get(path, ()))
            if not stays and any(concerns(line, part) for part in ended):
                notice(f"{line} (announced)")
            else:
                failed = True
                error(line)
    return int(failed)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the comparison."""
    parser = argparse.ArgumentParser(prog="python3 -m contracts", description=__doc__)
    parser.add_argument("--base", metavar="REVISION")
    options = cast("dict[str, str | None]", vars(parser.parse_args(argv)))
    try:
        return compare(Git(), options["base"])
    except (ReleaseError, RegisterError) as problem:
        error(str(problem))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

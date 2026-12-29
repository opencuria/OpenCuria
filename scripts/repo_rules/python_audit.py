"""Preserve pip-audit results by input. Block high, critical and unclassified findings."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from functools import cache
from pathlib import Path
from typing import Any

from repo_rules.repository import run_program

_GHSA = re.compile(r"GHSA-[23456789cfghjmpqrvwx]{4}(?:-[23456789cfghjmpqrvwx]{4}){2}")


@cache
def severity(advisory: str) -> str:
    """Use the structured public advisory, never a guess based on its description."""
    # Without a token GitHub allows 60 requests an hour per address, and CI shares
    # its addresses with strangers. Curl reads it from stdin: argv is public.
    token = os.environ.get("GH_TOKEN")
    config = f'header = "Authorization: Bearer {token}"' if token else ""
    result = run_program(
        [
            "curl",
            "-fsS",
            "--retry",
            "3",
            "--config",
            "-",
            f"https://api.github.com/advisories/{advisory}",
        ],
        stdin=config.encode(),
        seconds=90,
    )
    if result.returncode:
        reason = result.stderr.decode("utf-8", "replace").strip()
        sys.stderr.write(f"No rating for {advisory}: {reason}\n")
        return "unknown"
    entry = json.loads(result.stdout)
    if entry.get("ghsa_id") != advisory or entry.get("withdrawn_at"):
        return "unknown"
    return str(entry.get("severity", "unknown")).lower()


def classify(issue: dict[str, Any]) -> str:
    """Return a known severity or require review if GitHub has no classification."""
    aliases: list[object] = issue.get("aliases") or []
    identifiers: list[object] = [issue["id"], *aliases]
    for key in identifiers:
        if isinstance(key, str) and _GHSA.fullmatch(key):
            return severity(key)
    return "unknown"


def audit(source: Path, reports: Path) -> bool:
    """Keep the resolved inventory, issue IDs, fixes and ratings even on policy failure."""
    # pip omits its own build tools when it resolves a fresh environment.
    # Read every exact pin directly from the runner's complete, hashed locks.
    options = ["--disable-pip", "--require-hashes"] if source.suffix == ".lock" else []
    result = run_program(
        [
            # Resolving may run code of the packages; the token is not for them.
            "env",
            "--unset=GH_TOKEN",
            sys.executable,
            "-m",
            "pip_audit",
            *options,
            "--strict",
            "--progress-spinner",
            "off",
            "-f",
            "json",
            "--desc",
            "off",
            "-r",
            str(source),
        ],
        Path.cwd(),
    )
    if result.returncode not in (0, 1) or not result.stdout.strip():
        raise RuntimeError(f"No usable pip-audit result for {source}")
    report = json.loads(result.stdout)
    dependencies = report["dependencies"]
    if not dependencies:
        raise ValueError(f"No packages reported for {source}")
    count = 0
    passed = True
    for package in dependencies:
        if "skip_reason" in package or not package.get("version"):
            raise ValueError(f"Incomplete dependency inventory in {source}")
        for issue in package["vulns"]:
            level = classify(issue)
            issue["severity"] = level
            count += 1
            if level not in {"low", "medium", "moderate"}:
                passed = False
            sys.stdout.write(
                f"{source}: {package['name']}=={package['version']} "
                f"{issue['id']} ({level})\n"
            )
    target = reports / ("-".join(source.parts) + ".json")
    target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if result.returncode != int(count > 0):
        raise ValueError(f"Inconsistent pip-audit status for {source}")
    sys.stdout.write(f"{source}: {len(dependencies)} packages, {count} findings\n")
    return passed


def main() -> int:
    """Check all requirements, including those after a failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, required=True)
    parser.add_argument("requirements", nargs="+", type=Path)
    args = parser.parse_args()
    args.reports.mkdir(parents=True, exist_ok=True)
    failed = False
    for source in args.requirements:
        try:
            if not audit(source, args.reports):
                failed = True
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            sys.stderr.write(f"{source}: audit incomplete ({exc})\n")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())

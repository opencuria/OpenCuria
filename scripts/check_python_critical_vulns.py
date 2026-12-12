#!/usr/bin/env python3
"""Fail when a Python requirements file resolves to a critical vulnerability.

pip-audit lists the known vulnerabilities; each one's GitHub advisory decides
its severity, and only critical ones fail the audit.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GHSA_ALIAS_PATTERN = re.compile(
    r"^GHSA-[23456789cfghjmpqrvwx]{4}-[23456789cfghjmpqrvwx]{4}-[23456789cfghjmpqrvwx]{4}$"
)
SEVERITY_PATTERN = re.compile(
    r">\s*(Critical|High|Moderate|Low) severity\s*<", re.IGNORECASE
)


@dataclass(frozen=True)
class CriticalFinding:
    """A dependency version with a critical GitHub advisory."""

    requirements_file: Path
    package: str
    version: str
    advisory: str
    severity: str
    url: str


def parse_args() -> argparse.Namespace:
    """Return the requirements files to audit."""
    parser = argparse.ArgumentParser(
        description=(
            "Run pip-audit for one or more requirements files and fail only when "
            "a vulnerability resolves to critical severity."
        )
    )
    parser.add_argument("requirements_files", nargs="+", type=Path)
    return parser.parse_args()


def run_pip_audit(requirements_file: Path) -> dict[str, Any]:
    """Return pip-audit's JSON report of *requirements_file*."""
    result = subprocess.run(  # noqa: S603 -- this interpreter's pip-audit, no shell
        [
            sys.executable,
            "-m",
            "pip_audit",
            "--progress-spinner",
            "off",
            "-r",
            str(requirements_file),
            "-f",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(
            f"pip-audit failed for {requirements_file} with exit code "
            f"{result.returncode}.\n{result.stderr.strip()}"
        )

    stdout = result.stdout.strip()
    if not stdout:
        raise RuntimeError(
            f"pip-audit produced no JSON output for {requirements_file}.\n"
            f"{result.stderr.strip()}"
        )

    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"pip-audit returned invalid JSON for {requirements_file}: {exc}"
        ) from exc


def find_ghsa_alias(vulnerability: dict[str, Any]) -> str | None:
    """Return the GitHub advisory id of a pip-audit vulnerability, if any."""
    aliases: list[object] = vulnerability.get("aliases") or []
    candidates: list[object] = [vulnerability.get("id"), *aliases]
    for candidate in candidates:
        if isinstance(candidate, str) and GHSA_ALIAS_PATTERN.match(candidate):
            return candidate
    return None


def fetch_github_advisory_severity(ghsa_alias: str) -> str | None:
    """Return the severity GitHub's advisory page names, lower-cased."""
    try:
        with urllib.request.urlopen(
            urllib.request.Request(
                f"https://github.com/advisories/{ghsa_alias}",
                headers={"User-Agent": "OpenCuria-CI-Security-Audit"},
            ),
            timeout=30,
        ) as response:
            html = response.read().decode("utf-8", "ignore")
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Unable to fetch GitHub advisory {ghsa_alias}: {exc}"
        ) from exc

    match = SEVERITY_PATTERN.search(html)
    if not match:
        return None
    return match.group(1).lower()


def collect_critical_findings(
    requirements_file: Path,
) -> tuple[list[CriticalFinding], int]:
    """Return the critical findings and the number of all findings of a file."""
    audit_report = run_pip_audit(requirements_file)
    findings: list[CriticalFinding] = []
    vulnerability_count = 0

    for dependency in audit_report.get("dependencies", []):
        package_name = dependency.get("name", "<unknown>")
        package_version = dependency.get("version", "<unknown>")
        for vulnerability in dependency.get("vulns", []):
            vulnerability_count += 1
            ghsa_alias = find_ghsa_alias(vulnerability)
            if not ghsa_alias:
                continue

            severity = fetch_github_advisory_severity(ghsa_alias)
            if severity != "critical":
                continue

            findings.append(
                CriticalFinding(
                    requirements_file=requirements_file,
                    package=package_name,
                    version=package_version,
                    advisory=ghsa_alias,
                    severity=severity,
                    url=f"https://github.com/advisories/{ghsa_alias}",
                )
            )

    return findings, vulnerability_count


def main() -> int:
    """Audit every requirements file; return 1 on a critical finding."""
    args = parse_args()
    critical_findings: list[CriticalFinding] = []
    scanned_vulnerabilities = 0

    for requirements_file in args.requirements_files:
        findings, vulnerability_count = collect_critical_findings(requirements_file)
        critical_findings.extend(findings)
        scanned_vulnerabilities += vulnerability_count

    if critical_findings:
        sys.stdout.write("Critical Python vulnerabilities detected:\n")
        for finding in critical_findings:
            sys.stdout.write(
                f"- {finding.requirements_file}: {finding.package}=={finding.version} "
                f"({finding.advisory}, {finding.severity}) {finding.url}\n"
            )
        return 1

    sys.stdout.write(
        "No critical Python vulnerabilities detected "
        f"across {len(args.requirements_files)} requirement file(s). "
        f"Observed {scanned_vulnerabilities} total known vulnerability finding(s).\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

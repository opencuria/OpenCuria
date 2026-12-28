"""Skipped tests of a CI test job: only those the job expects to skip.

A test that skips itself where a tool or service is missing keeps a local run
green, but in CI the same skip means the job image lost what the test needs
(redis-server, ffmpeg, Node, the Codex runtime, qemu-img, ...), and the job
would pass with the test never run. After its pytest run, each Python test job
checks its JUnit report (``--junitxml``): every skip must match a reason this
module expects for the project, each with why CI lacks it.

Usage, from ``scripts/``: ``python3 -m repo_rules.test_skips <project>
<JUnit report>``.
"""

from __future__ import annotations

import argparse
import html
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Expected:
    """A skip reason a CI job may report, and why the job lacks what it needs."""

    pattern: str
    why: str


@dataclass(frozen=True)
class Skip:
    """A skipped test of a JUnit report: its module path, name and message."""

    module: str
    name: str
    message: str


#: Skips the runner's test job expects.
RUNNER_SKIPS = (
    Expected(
        r"^set (CUA_TEST_NODE_ARCHIVE|CLAUDE_TEST_BINARY|CLAUDE_TEST_RELEASE_MANIFEST) ",
        "release archives and binaries the job does not download",
    ),
    Expected(
        r"^official (Windows )?package not available locally$",
        "the official Codex packages are not downloaded",
    ),
    Expected(r"^Real display test needs Xvfb", "the job has no X server"),
    Expected(
        r"^missing live X11 integration tools: ",
        "the job installs no X server (Xvnc) or X11 clipboard clients",
    ),
    Expected(r"^Python tkinter is unavailable$", "the job's Python has no tkinter"),
    Expected(
        r"^needs (root and unshare|nft|CAP_NET_ADMIN and ss)$",
        "the job runs unprivileged, without network namespaces or nftables",
    ),
)
EXPECTED: Mapping[str, tuple[Expected, ...]] = {
    "backend": (
        Expected(r"^needs OLDER_RELEASE ", "the job mixed-versions runs these"),
    ),
    "runner": RUNNER_SKIPS,
    "push-proxy": (),
    "scripts": (),
}


_CASE = re.compile(
    r"<testcase\b(?P<attributes>[^>]*?)(?:/>|>(?P<body>.*?)</testcase>)", re.S
)
_SKIPPED = re.compile(r"<skipped\b[^>]*?\bmessage=\"(?P<message>[^\"]*)\"")


def _attribute(attributes: str, name: str) -> str:
    match = re.search(rf'\b{name}="(?P<value>[^"]*)"', attributes)
    return html.unescape(match.group("value")) if match else ""


def skips(report: str) -> list[Skip]:
    """Return the skipped tests of a pytest JUnit XML report.

    The report is pytest's own (one ``testcase`` element per test, attribute
    values escaped), read with expressions instead of an XML parser.
    """
    found: list[Skip] = []
    for case in _CASE.finditer(report):
        skipped = _SKIPPED.search(case.group("body") or "")
        if skipped is not None:
            message = html.unescape(skipped.group("message"))
            found.append(
                Skip(
                    _attribute(case.group("attributes"), "classname"),
                    _attribute(case.group("attributes"), "name"),
                    message.removeprefix("Skipped: ").strip(),
                )
            )
    return found


def skip_problems(
    project: str,
    found: Iterable[Skip],
    expected: Mapping[str, tuple[Expected, ...]] = EXPECTED,
) -> list[str]:
    """Return every skip the project's CI job does not expect."""
    problems: list[str] = []
    for skip in found:
        where = f"{project}: {skip.module}::{skip.name} skipped ({skip.message!r})"
        if not any(
            re.search(e.pattern, skip.message, re.IGNORECASE) for e in expected[project]
        ):
            problems.append(f"{where}: CI must run it; install what it needs")
    return problems


# These suites prove release boundaries. A green report after a file was
# accidentally removed from collection must not count as evidence for one.
_REQUIRED = {
    "backend": (
        "apps.accounts.test_api_auth",
        "apps.accounts.test_api_auth_api_keys",
        "apps.accounts.test_api_sessions",
        "apps.credentials.services.test_credentials_visibility",
        "apps.credentials.services.test_provider_secrets",
        "apps.harness.permissions.test_scopes",
        "apps.harness.test_redaction",
        "apps.mcp_app.test_tenancy",
        "apps.mobile_apps.services.test_backends",
        "apps.mobile_apps.services.test_published_apps",
        "apps.mobile_apps.test_api",
        "apps.oauth_server.services.test_authorization",
        "apps.oauth_server.services.test_tokens",
        "apps.organizations.api.test_organizations_permissions",
        "apps.runners.api.test_workspaces_sharing",
        "apps.runners.services.domains.test_desktop_sessions",
        "apps.runners.services.infra.test_preview_hosts",
        "apps.runners.services.test_previews",
        "config.settings.test_logging_setup_secret_safe",
    ),
    "runner": (
        "runtime.qemu.test_guest_isolation",
        "runtime.qemu.test_network_filter",
        "services.test_credentials",
        "services.test_workspace_helpers_redaction",
    ),
    "push-proxy": ("test_app_limits", "test_handles", "test_logs"),
    "scripts": (
        "release.tests.test_signatures",
        "release.tests.test_publish",
        "release.tests.test_withdraw",
        "live_update.tests.test_restore",
        "repo_rules.tests.test_python_audit",
    ),
}


def missing_suites(project: str, report: str) -> list[str]:
    """Require evidence that each release suite ran at least one test successfully."""
    passed = {
        _attribute(case.group("attributes"), "classname")
        for case in _CASE.finditer(report)
        if not re.search(r"<(?:skipped|failure|error)\b", case.group("body") or "")
    }
    missing: list[str] = []
    for module in _REQUIRED[project]:
        # Pytest roots the scripts report at scripts/; each package owns its tests.
        name = module if project == "scripts" else f"tests.{module}"
        if not any(item == name or item.startswith(f"{name}.") for item in passed):
            missing.append(f"{project}: no passing test in {name}")
    return missing


def main(argv: Sequence[str] | None = None) -> int:
    """Check one JUnit report against its project's expected skips."""
    parser = argparse.ArgumentParser(description="Check the skips of a CI test job.")
    parser.add_argument("project", choices=sorted(EXPECTED))
    parser.add_argument("report", type=Path)
    arguments = parser.parse_args(argv)
    report = Path(arguments.report).read_text(encoding="utf-8")
    found = skips(report)
    problems = skip_problems(str(arguments.project), found)
    problems.extend(missing_suites(str(arguments.project), report))
    for problem in problems:
        sys.stdout.write(f"{problem}\n")
    sys.stdout.write(
        f"skips {arguments.project}: {len(found)} skipped, {len(problems)} problems\n"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

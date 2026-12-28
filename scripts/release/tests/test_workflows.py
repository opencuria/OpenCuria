"""Tests that the workflows of GitHub do what the commands here rely on.

They read the files as text: no installed YAML parser is part of the scripts' tools.
"""

import re

import pytest

from release.__main__ import COMMANDS
from release.registry import IMAGES
from release.versions import LOCAL_VERSION
from repo_rules.repository import REPO_ROOT

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CI = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")


def jobs(workflow):
    """Return the text of every job by its name."""
    _, _, text = workflow.partition("\njobs:\n")
    parts = re.split(r"^  ([\w-]+):\n", text, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def needs(job):
    match = re.search(r"^    needs:\s*(?:\[([^\]]*)\]|(\S+))$", job, re.MULTILINE)
    assert match
    return {name.strip() for name in (match[1] or match[2]).split(",") if name.strip()}


def test_a_release_waits_for_every_other_job():
    every = set(jobs(CI))

    assert needs(jobs(CI)["release"]) == every - {"release"}
    assert needs(jobs(CI)["version"]) == every - {"version", "build-images", "release"}
    assert needs(jobs(CI)["build-images"]) == {"version"}


def test_release_jobs_wait_for_each_other_and_are_never_cancelled():
    group = "    concurrency:\n      group: release\n      cancel-in-progress: false\n"

    assert group in jobs(CI)["release"]


def test_a_failed_job_is_never_ignored():
    for name, job in jobs(CI).items():
        assert "continue-on-error" not in job, name
        assert not re.search(r"^    if: .*(always|failure|cancelled)\(", job, re.M), (
            name
        )


def test_a_run_started_by_hand_publishes_as_well():
    """GitHub drops a waiting push for it, and nobody else would release that commit."""
    condition = re.search(r"^    if: (.*)$", jobs(CI)["version"], re.MULTILINE)

    assert "\n  workflow_dispatch:\n" in CI
    assert condition
    assert condition[1] == (
        "github.ref == 'refs/heads/main' || github.ref == 'refs/heads/dev'"
    )


def test_only_jobs_in_the_environment_of_the_releases_see_the_signing_key():
    for path in WORKFLOWS.glob("*.yml"):
        for name, job in jobs(path.read_text(encoding="utf-8")).items():
            sees = "secrets.RELEASE_SIGNING_KEY" in job
            assert sees == ("\n    environment: release\n" in job), (path.name, name)
    assert CI.count("secrets.RELEASE_SIGNING_KEY") == 2


def test_no_action_of_others_can_change_unseen():
    """A tag can be moved; its commit is named by ``git ls-remote <repository> <tag>``."""
    pinned = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
    versions: dict[str, set[str]] = {}
    for path in (REPO_ROOT / ".github").rglob("*.y*ml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            used = re.match(r"\s*(?:- )?uses:\s*(.*)", line)
            if used is None or used[1].startswith("./"):
                continue
            assert pinned.fullmatch(used[1]), f"{path.name}: {used[1]}"
            versions.setdefault(used[1].partition("@")[0], set()).add(used[1])
    assert versions
    assert [found for found in versions.values() if len(found) > 1] == []


def test_the_images_of_a_release_are_built_and_only_pushed_by_digest():
    job = jobs(CI)["build-images"]

    assert tuple(re.findall(r"^          - name: (\S+)$", job, re.MULTILINE)) == IMAGES
    assert "push-by-digest=true" in job
    assert not re.search(r"^ +tags:", job, re.MULTILINE)


def test_the_images_learn_their_version():
    entries = re.findall(
        r"dockerfile: \./(\S+)\n +version-argument: (\w+)\n",
        jobs(CI)["build-images"],
    )

    assert [path.partition("/")[0] for path, _ in entries] == ["backend", "webapp"]
    for path, argument in entries:
        lines = (REPO_ROOT / path).read_text(encoding="utf-8").splitlines()
        declared = lines.index(f"ARG {argument}={LOCAL_VERSION}")
        assert lines[declared + 1] == f"ENV {argument}=${argument}"


def test_the_images_take_todays_fixes_and_fail_on_those_they_lack():
    job = jobs(CI)["build-images"]
    dockerfiles = re.findall(r"^ +dockerfile: \./(\S+)$", job, re.MULTILINE)
    scans = re.findall(r"uses: anchore/scan-action@.*\n((?: {8,}.*\n)+)", job)

    assert "            PACKAGES_AS_OF=${{ steps.packages.outputs.day }}\n" in job
    assert len(dockerfiles) == len(IMAGES)
    for path in dockerfiles:
        final = (REPO_ROOT / path).read_text(encoding="utf-8").rpartition("\nFROM ")[2]
        assert re.search(
            r"^ARG PACKAGES_AS_OF\nRUN (apk upgrade|apt-get update && apt-get upgrade) ",
            final,
            re.MULTILINE,
        ), path
    assert [re.findall(r"sbom: reports/(\w+)\.", scan) for scan in scans] == [
        ["amd64"],
        ["arm64"],
    ]
    for scan in scans:
        assert "severity-cutoff: high\n" in scan
        assert "only-fixed: true\n" in scan


def test_nothing_but_the_release_jobs_may_write():
    allowed = {"ci.yml": {"version", "release"}, "testflight-dev.yml": {"mark"}}
    for path in WORKFLOWS.glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        head = text.partition("\njobs:\n")[0]
        assert "\npermissions:\n  contents: read\n" in head, path.name
        writing = {name for name, job in jobs(text).items() if "contents: write" in job}
        assert writing <= allowed.get(path.name, {path.stem}), path.name


@pytest.mark.parametrize("command", [name for name in COMMANDS if name != "create-key"])
def test_every_command_is_called_with_its_options(command):
    calls = [
        line
        for path in WORKFLOWS.glob("*.yml")
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(rf"run: python3 -m release {command}\b", line)
    ]

    assert len(calls) == 1
    assert tuple(re.findall(r"--[\w-]+", calls[0])) == COMMANDS[command][1]

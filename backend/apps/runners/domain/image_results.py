"""Runner reports about image builds and workspace captures."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

#: An id as the runner reported it (text) or as the backend parsed it.
ReportedId = str | uuid.UUID


@dataclass(frozen=True)
class BuildResult:
    """A runner's report that an image build finished (no ``error``) or failed."""

    task_id: ReportedId
    build_job_id: ReportedId
    runner_id: ReportedId | None
    runner_ref: str = ""
    error: str | None = None
    #: Reported value; the repository accepts only a positive integer.
    min_disk_size_gb: object = None


@dataclass(frozen=True)
class CaptureResult:
    """A runner's report that a workspace capture finished (no ``error``) or failed."""

    task_id: ReportedId
    workspace_id: ReportedId
    runner_id: ReportedId | None
    runner_ref: str = ""
    #: Reported values; the repository accepts only non-negative and positive
    #: integers.
    size_bytes: object = None
    error: str | None = None
    min_disk_size_gb: object = None

"""
Enums for the runners app.

Backend workflow and selection states are authoritative here (the workspace
lifecycle states are in ``common.workspace_lifecycle``). The runner owns
physical guest states; authenticated results and observations map those into
these control-plane states without deciding workflow policy.
"""

from __future__ import annotations

from django.db import models


class RunnerStatus(models.TextChoices):
    """Connection status of a runner."""

    ONLINE = "online", "Online"
    OFFLINE = "offline", "Offline"


class RunnerUpdateState(models.TextChoices):
    """What a runner's self-update does, or how the last one ended."""

    #: For running image builds and captures.
    WAITING = "waiting", "Waiting"
    PREPARING = "preparing", "Preparing"
    SWITCHING = "switching", "Switching"
    DONE = "done", "Done"
    FAILED = "failed", "Failed"


class TaskType(models.TextChoices):
    """Types of tasks the backend can dispatch to runners."""

    CREATE_WORKSPACE = "create_workspace", "Create Workspace"
    UPDATE_WORKSPACE = "update_workspace", "Update Workspace"
    STOP_WORKSPACE = "stop_workspace", "Stop Workspace"
    RESUME_WORKSPACE = "resume_workspace", "Resume Workspace"
    REMOVE_WORKSPACE = "remove_workspace", "Remove Workspace"
    START_TERMINAL = "start_terminal", "Start Terminal"
    START_DESKTOP = "start_desktop", "Start Desktop"
    STOP_DESKTOP = "stop_desktop", "Stop Desktop"
    CREATE_IMAGE_INSTANCE = "create_image_instance", "Create Image Instance"
    DELETE_IMAGE = "delete_image", "Delete Image"
    CREATE_WORKSPACE_FROM_IMAGE_INSTANCE = (
        "create_workspace_from_image_instance",
        "Create Workspace From Image Instance",
    )
    BUILD_IMAGE = "build_image", "Build Image"
    INJECT_CREDENTIALS = "inject_credentials", "Inject Credentials"


class TaskStatus(models.TextChoices):
    """Execution status of a dispatched task."""

    PENDING = "pending", "Pending"
    IN_PROGRESS = "in_progress", "In Progress"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"


class ProcessStatus(models.TextChoices):
    """Lifecycle status of a workspace background process."""

    RUNNING = "running", "Running"
    EXITED = "exited", "Exited"
    KILLED = "killed", "Killed"
    FAILED = "failed", "Failed"


class ProcessKind(models.TextChoices):
    """Persistence scope of a workspace background process."""

    PERSISTENT = "persistent", "Persistent"
    TEMP = "temp", "Temp"

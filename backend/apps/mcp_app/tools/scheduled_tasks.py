"""Scheduled task tools: prompts that start a new chat on a schedule."""

from __future__ import annotations

from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.permissions.approvals import Approval
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.registry import (
    Merge,
    PublicVariant,
    Tenancy,
    ToolContract,
    ToolSpec,
    registrar,
)
from apps.mcp_app.results import compact, paginate, preview
from apps.mcp_app.schema import (
    OFFSET,
    WAIT_SECONDS,
    JsonSchema,
    array,
    boolean,
    enum,
    integer,
    limit,
    obj,
    string,
    string_list,
)
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.workspace_sharing import WorkspaceAccess

from .chat_transcripts import reply_since, wait_for_chat

TOOLS: list[ToolSpec] = []
tool = registrar(TOOLS)

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
TASK_REF = string("Scheduled task ID or exact name.")

#: Tools on one scheduled task act in its organization.
ON_TASK = Tenancy(refs=("scheduled_task",))

SCHEDULE_FIELDS = {
    "recurrence": enum(
        ["once", "daily", "weekly", "cron"],
        "'once': a single run at run_date + time. 'daily': every day at time. "
        "'weekly': at time on weekdays. 'cron': cron_expression (time unused).",
    ),
    "run_date": string(
        "For 'once': the local date YYYY-MM-DD; with time it must lie in the future.",
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    ),
    "time": string(
        "Local time of day HH:MM (24h) in timezone, default 09:00.",
        pattern=r"^([01]\d|2[0-3]):[0-5]\d$",
    ),
    "weekdays": array(
        {"type": "string", "enum": [*WEEKDAYS]},
        "For 'weekly': days to run, e.g. ['mon', 'thu'].",
        minItems=1,
        uniqueItems=True,
    ),
    "cron_expression": string(
        "For 'cron': five-field cron in local time, e.g. '0 9 * * 1-5' (09:00 on "
        "weekdays) or '*/30 8-18 * * *'; separate several expressions with ';'."
    ),
    "timezone": string(
        "IANA time zone for time/run_date/cron, e.g. 'Europe/Berlin' (default "
        "UTC). Use the user's time zone."
    ),
}


def _run_fields(default_mode: str) -> dict[str, JsonSchema]:
    """Return the agent settings of a task; *default_mode* names the default."""
    return {
        "engine": enum(
            ["native", "claude", "codex"],
            "Agent engine (default native); external engines must be connected.",
        ),
        "model": string("Model ID from model_list; omit for the engine default."),
        "reasoning_effort": string(
            "Reasoning effort from model_list.reasoning_efforts, e.g. 'high' or "
            "'ultra' when supported. An empty string uses the engine/agent "
            "default; omitting it on update keeps the saved effort."
        ),
        "mode": enum(
            ["build", "plan"],
            f"'build' or 'plan' (read-only); new tasks default to {default_mode}.",
        ),
        "skills": string_list("Skill IDs or names the agent should follow."),
    }


# ---------------------------------------------------------------------------
# Presenters
# ---------------------------------------------------------------------------


def _schedule_text(task: ScheduledTask) -> str:
    """Describe a task's cadence the way a user would."""
    at = f"{task.local_time.strftime('%H:%M')} {task.timezone_name}"
    if task.recurrence == "once":
        return f"once on {task.run_date} at {at}"
    if task.recurrence == "daily":
        return f"daily at {at}"
    if task.recurrence == "weekly":
        days = ", ".join(WEEKDAYS[day].capitalize() for day in task.weekdays or [])
        return f"weekly on {days} at {at}"
    return f"cron '{task.cron_expression}' ({task.timezone_name})"


def _status(task: ScheduledTask) -> str:
    if task.enabled:
        return "active"
    return "ended" if task.recurrence == "once" else "paused"


def _summary(task: ScheduledTask) -> dict[str, Any]:
    return compact(
        {
            "scheduled_task_id": task.id,
            "name": task.name,
            "workspace": task.workspace.name,
            "workspace_id": task.workspace_id,
            "schedule": _schedule_text(task),
            "status": _status(task),
            "next_run_at": task.next_run_at if task.enabled else None,
            "prompt_preview": preview(task.prompt, 120),
        }
    )


def _run(run: ScheduledTaskRun) -> dict[str, Any]:
    message = run.assistant_message
    return compact(
        {
            "run_id": run.id,
            "scheduled_for": run.scheduled_for,
            "trigger": run.trigger,
            "status": run.status,
            "chat_id": run.session_id,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "error": run.error or (message.error if message else ""),
            "reason": run.reason,
        }
    )


def _full(ctx: ToolContext, task: ScheduledTask, runs: int) -> dict[str, Any]:
    data = _summary(task)
    data.pop("prompt_preview", None)
    data.update(
        compact(
            {
                "prompt": task.prompt,
                "recurrence": task.recurrence,
                "run_date": task.run_date,
                "time": task.local_time.strftime("%H:%M"),
                "weekdays": [WEEKDAYS[day] for day in task.weekdays or []],
                "cron_expression": task.cron_expression,
                "timezone": task.timezone_name,
                "engine": task.harness_id,
                "model": task.model or "default",
                "reasoning_effort": task.reasoning_effort,
                "mode": task.mode,
                "skills": list(resolve.skill_names(ctx, task.skill_ids).values()),
                "created_at": task.created_at,
            }
        )
    )
    if runs:
        history = ScheduledTaskService().list_runs(task)
        data["recent_runs"] = [_run(run) for run in history[:runs]]
        data["total_runs"] = len(history)
    return data


def _values(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Map tool arguments onto the scheduled task service fields."""
    renames = {
        "time": "local_time",
        "timezone": "timezone_name",
        "engine": "harness_id",
    }
    values: dict[str, Any] = {}
    for key in (
        "name",
        "prompt",
        "mode",
        "model",
        "reasoning_effort",
        "engine",
        "recurrence",
        "run_date",
        "time",
        "cron_expression",
        "timezone",
        "enabled",
    ):
        if key in args:
            values[renames.get(key, key)] = args[key]
    if "weekdays" in args:
        values["weekdays"] = [WEEKDAYS.index(day) for day in args["weekdays"]]
    if "skills" in args:
        values["skill_ids"] = resolve.skill_ids(ctx, args["skills"])
    return values


def _create_approval(_ctx: ToolContext, args: dict[str, Any]) -> Approval:
    """Scheduled prompts run later without the user watching: approve them."""
    return Approval(
        f"schedule task '{args['name']}' in workspace '{args['workspace']}'"
    )


def _update_approval(_ctx: ToolContext, args: dict[str, Any]) -> Approval:
    return Approval(f"change scheduled task '{args['scheduled_task']}'")


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@tool(
    ToolContract(
        "scheduled_task_list",
        title="List scheduled tasks",
        read_only=True,
        input_schema=obj(
            {
                "workspace": string("Optional workspace ID or name to filter by."),
                "status": enum(
                    ["active", "paused", "ended"],
                    "Optional filter: active, paused (disabled recurring) or ended "
                    "(one-time task that already ran).",
                ),
                "limit": limit(50, 200),
                "offset": OFFSET,
            }
        ),
        description="""
            List the user's scheduled tasks, ordered by next run: each starts a new
            chat with a fixed prompt in a workspace on a schedule (once, daily,
            weekly or cron). Use scheduled_task_get for the full prompt and the
            run history.
        """,
        tenancy=Tenancy(
            refs=("workspace",),
            merge=Merge("scheduled_tasks", sort_key="next_run_at"),
        ),
    )
)
async def scheduled_task_list(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List scheduled tasks (the ``scheduled_task_list`` tool)."""

    def build() -> dict[str, Any]:
        tasks = ScheduledTaskService().list(
            organization_id=ctx.organization_id, owner_id=ctx.user.id
        )
        if args.get("workspace"):
            workspace = resolve.workspace(
                ctx, args["workspace"], access=WorkspaceAccess.USE
            )
            tasks = [task for task in tasks if task.workspace_id == workspace.id]
        rows = [
            _summary(task)
            for task in tasks
            if not args.get("status") or _status(task) == args["status"]
        ]
        page, meta = paginate(
            rows, limit=args.get("limit", 50), offset=args.get("offset", 0)
        )
        return {"scheduled_tasks": page, **meta}

    return await sync_to_async(build)()


@tool(
    ToolContract(
        "scheduled_task_get",
        title="Get scheduled task",
        read_only=True,
        input_schema=obj(
            {
                "scheduled_task": TASK_REF,
                "runs": integer(
                    "Number of most recent runs to include (default 5, 0 = none).",
                    minimum=0,
                    maximum=50,
                    default=5,
                ),
            },
            ("scheduled_task",),
        ),
        description="""
            Get one scheduled task: prompt, schedule, engine/model/skills and its
            most recent runs with status and the chat_id each run created (read
            the outcome with chat_read).
        """,
        tenancy=ON_TASK,
    )
)
async def scheduled_task_get(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Get scheduled task (the ``scheduled_task_get`` tool)."""

    def build() -> dict[str, Any]:
        task = resolve.scheduled_task(ctx, args["scheduled_task"])
        return _full(ctx, task, args.get("runs", 5))

    return await sync_to_async(build)()


def _create_schema(default_mode: str) -> JsonSchema:
    """Return scheduled_task_create's arguments for a mode default."""
    return obj(
        {
            "name": string("Short name, e.g. 'Nightly dependency check'.", minLength=1),
            "workspace": string("Workspace ID or exact name the agent runs in."),
            "prompt": string(
                "The task the agent receives on every run; make it self-contained "
                "(it starts a fresh chat without earlier context).",
                minLength=1,
            ),
            **SCHEDULE_FIELDS,
            **_run_fields(default_mode),
            "enabled": boolean("Whether the schedule is active (default true)."),
        },
        ("name", "workspace", "prompt", "recurrence"),
    )


def _update_schema(default_mode: str) -> JsonSchema:
    """Return scheduled_task_update's arguments for a mode default."""
    return obj(
        {
            "scheduled_task": TASK_REF,
            "name": string("New name.", minLength=1),
            "workspace": string("Move the task to another workspace (ID or name)."),
            "prompt": string("New prompt.", minLength=1),
            **SCHEDULE_FIELDS,
            **_run_fields(default_mode),
            "enabled": boolean(
                "false pauses the schedule, true resumes it (a one-time task "
                "needs a future run_date and time to be re-enabled)."
            ),
        },
        ("scheduled_task",),
    )


@tool(
    ToolContract(
        "scheduled_task_create",
        title="Create scheduled task",
        input_schema=_create_schema("your own mode"),
        description="""
            Schedule a prompt: on each occurrence OpenCuria starts a new chat in
            the workspace (starting a stopped workspace first). Examples:
            recurrence='once' with run_date and time; recurrence='weekly' with
            weekdays=['mon'] and time='08:30'; recurrence='cron' with
            cron_expression='0 9 * * 1-5'. Always pass the user's timezone.
        """,
        approval=_create_approval,
        tenancy=Tenancy(refs=("workspace",)),
        public=PublicVariant(input_schema=_create_schema("build")),
    )
)
async def scheduled_task_create(
    ctx: ToolContext, args: dict[str, Any]
) -> dict[str, Any]:
    """Create scheduled task (the ``scheduled_task_create`` tool)."""
    mode = ctx.mode_for(args.get("mode"))

    def create() -> dict[str, Any]:
        workspace = resolve.workspace(
            ctx, args["workspace"], access=WorkspaceAccess.USE
        )
        task = ScheduledTaskService().create(
            organization_id=ctx.organization_id,
            owner_id=ctx.user.id,
            workspace_id=workspace.id,
            values={**_values(ctx, args), "mode": mode},
        )
        return _full(ctx, task, 0)

    return await sync_to_async(create)()


@tool(
    ToolContract(
        "scheduled_task_update",
        title="Update scheduled task",
        destructive=True,
        idempotent=True,
        input_schema=_update_schema("your own mode"),
        description="""
            Change a scheduled task; only the fields you pass change. Pause or
            resume it with enabled. When changing the cadence pass recurrence
            together with its fields (run_date, weekdays or cron_expression).
        """,
        approval=_update_approval,
        tenancy=ON_TASK,
        public=PublicVariant(input_schema=_update_schema("build")),
    )
)
async def scheduled_task_update(
    ctx: ToolContext, args: dict[str, Any]
) -> dict[str, Any]:
    """Update scheduled task (the ``scheduled_task_update`` tool)."""

    def update() -> dict[str, Any]:
        service = ScheduledTaskService()
        task = resolve.scheduled_task(ctx, args["scheduled_task"])
        ctx.mode_for(args.get("mode") or task.mode)
        workspace_id = (
            resolve.workspace(ctx, args["workspace"], access=WorkspaceAccess.USE).id
            if args.get("workspace")
            else None
        )
        updated = service.update(task, _values(ctx, args), workspace_id=workspace_id)
        return _full(ctx, updated, 0)

    return await sync_to_async(update)()


@tool(
    ToolContract(
        "scheduled_task_delete",
        title="Delete scheduled task",
        destructive=True,
        input_schema=obj({"scheduled_task": TASK_REF}, ("scheduled_task",)),
        description="""
            Delete a scheduled task so it never runs again. Chats created by past
            runs are kept. To stop it only temporarily use scheduled_task_update
            with enabled=false.
        """,
        tenancy=ON_TASK,
    )
)
async def scheduled_task_delete(
    ctx: ToolContext, args: dict[str, Any]
) -> dict[str, Any]:
    """Delete scheduled task (the ``scheduled_task_delete`` tool)."""

    def delete() -> dict[str, Any]:
        task = resolve.scheduled_task(ctx, args["scheduled_task"])
        ScheduledTaskService().delete(task)
        return {"scheduled_task_id": task.id, "name": task.name, "deleted": True}

    return await sync_to_async(delete)()


@tool(
    ToolContract(
        "scheduled_task_run_now",
        title="Run scheduled task now",
        input_schema=obj(
            {"scheduled_task": TASK_REF, "wait_seconds": WAIT_SECONDS},
            ("scheduled_task",),
        ),
        description="""
            Run a scheduled task immediately, independent of its schedule (also
            works for paused tasks). Starts a new chat; the result includes its
            chat_id and, with wait_seconds, the agent's reply.
        """,
        tenancy=ON_TASK,
    )
)
async def scheduled_task_run_now(
    ctx: ToolContext, args: dict[str, Any]
) -> dict[str, Any]:
    """Run scheduled task now (the ``scheduled_task_run_now`` tool)."""
    task = await sync_to_async(resolve.scheduled_task)(ctx, args["scheduled_task"])
    ctx.mode_for(task.mode)
    run = await ScheduledRunLauncher().run_now(task)
    data: dict[str, Any] = {"scheduled_task": task.name}
    data["run"] = await sync_to_async(_run)(run)
    if run.session_id and args.get("wait_seconds"):
        await wait_for_chat(run.session_id, args["wait_seconds"])
        data.update(await sync_to_async(reply_since)(run.session_id, 0))
    elif run.session_id:
        data["next_step"] = (
            "Read the agent's progress with chat_read (chat_id from run)."
        )
    return data

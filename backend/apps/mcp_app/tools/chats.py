"""Chat tools: read conversations with agents and drive them.

A chat is a harness session: a conversation with an agent that runs inside
one workspace. Runs are asynchronous; tools that start work can optionally
wait (bounded) until the agent finishes its turn or needs input, so a model
gets the reply without polling.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.execution.service import get_harness_service
from apps.harness.interactions.access import InteractionAccessService
from apps.harness.models.sessions import HarnessSession
from apps.harness.permissions.approvals import Approval
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.settings import SessionSettingsService
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.registry import (
    Merge,
    PublicVariant,
    Tenancy,
    ToolContract,
    ToolSpec,
    registrar,
)
from apps.mcp_app.results import compact, paginate, timestamp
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
from apps.runners.services.composition import get_runner_service
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess

from .chat_transcripts import (
    TranscriptPage,
    chat_header,
    chat_state,
    is_running,
    part_detail,
    pending_inputs,
    reply_since,
    transcript,
    wait_for_chat,
)

log = structlog.get_logger(__name__)

TOOLS: list[ToolSpec] = []
tool = registrar(TOOLS)

ENGINES = ["native", "claude", "codex"]

CHAT_ID = string("Chat ID (UUID) from chat_list or chat_start.")

#: Tools on one chat act in its workspace's organization.
ON_CHAT = Tenancy(refs=("chat_id",))


OwnedChat = tuple[HarnessSession, resolve.WorkspaceLabel]


def _owned_chat(
    ctx: ToolContext, chat_id: str, access: WorkspaceAccess = WorkspaceAccess.USE
) -> OwnedChat:
    """Return ``(session, workspace)`` for a chat in a workspace the caller uses.

    These are the caller's workspaces and those shared with them for use;
    *access* asks for more.
    """
    session_id = resolve.chat_id(chat_id)
    not_found = resolve.chat_not_found(session_id)
    try:
        session = ConversationService().get_session(session_id)
        workspace = get_runner_service().workspace_access.get_workspace_for_user(
            session.workspace_id,
            user=ctx.user,
            organization_id=ctx.organization_id,
            access=access,
        )
    except NotFoundError:
        raise not_found from None
    return session, resolve.WorkspaceLabel(id=workspace.id, name=workspace.name)


def _require_running_workspace(workspace: resolve.VisibleWorkspace) -> None:
    status = workspace.status
    if status == WorkspaceStatus.RUNNING.value:
        return
    name = workspace.name or workspace.id
    if status == WorkspaceStatus.STOPPED.value:
        raise ToolError(
            f"Workspace '{name}' is stopped. Start it with workspace_start "
            "(wait_seconds=60), then retry."
        )
    raise ToolError(
        f"Workspace '{name}' is {status}; chats need a running workspace. Check "
        "it with workspace_get."
    )


def _require_other_tree(ctx: ToolContext, session: HarnessSession) -> None:
    """Refuse to drive the caller's own chat or one of its subagent chats."""
    if ctx.session_id is None:
        return
    conversations = ConversationService()
    try:
        own = conversations.root_id(conversations.get_session(ctx.session_id))
    except NotFoundError:
        own = ctx.session_id
    if conversations.root_id(session) == own:
        raise ToolError(
            "This is your own chat (or one of its subagents). Agents cannot "
            "send to, answer, stop or delete their own conversation."
        )


def _other_chat(ctx: ToolContext, chat_id: str) -> OwnedChat:
    """Resolve an owned chat outside the caller's own chat tree."""
    session, workspace = _owned_chat(ctx, chat_id)
    _require_other_tree(ctx, session)
    return session, workspace


def _start_approval(ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Ask the user before starting an agent in another workspace."""
    try:
        workspace = resolve.workspace(
            ctx, args["workspace"], access=WorkspaceAccess.USE
        )
    except ToolError:
        return Approval(f"start an agent in workspace '{args['workspace']}'")
    if workspace.id == ctx.workspace_id:
        return None
    return Approval(
        f"start an agent in workspace '{workspace.name}'", subject=str(workspace.id)
    )


def _send_approval(ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Ask the user before prompting an agent in another workspace."""
    return _prompting(ctx, args, "send a message to")


def _respond_approval(ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Ask the user as well: an answer steers that agent like a message."""
    return _prompting(ctx, args, "answer the agent in")


def _prompting(ctx: ToolContext, args: dict[str, Any], what: str) -> Approval | None:
    try:
        session, workspace = _owned_chat(ctx, args["chat_id"])
    except ToolError:
        return None  # Not the user's chat: the call fails without effect.
    if workspace.id == ctx.workspace_id:
        return None
    return Approval(
        f"{what} chat '{session.title or session.id}' in workspace '{workspace.name}'",
        subject=str(session.id),
    )


def _list(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    if args.get("workspace"):
        workspaces = [
            resolve.workspace(ctx, args["workspace"], access=WorkspaceAccess.USE)
        ]
    else:
        workspaces = [
            workspace
            for workspace in resolve.list_workspaces(ctx)
            if workspace.access.allows(WorkspaceAccess.USE)
        ]
    rows = ConversationService().list_conversations(
        workspace_ids=[w.id for w in workspaces],
    )
    rows.sort(key=lambda row: row["last_message_at"], reverse=True)
    wanted = args.get("state")
    query = (args.get("query") or "").strip().casefold()
    chats = []
    for row in rows:
        state = (
            "waiting_for_input"
            if row["needs_attention"]
            else "running"
            if row["status"] == "busy"
            else "idle"
        )
        if wanted == "unread":
            if not row["unread"]:
                continue
        elif wanted and wanted != state:
            continue
        if query and query not in (row["title"] or "").casefold():
            continue
        chats.append(
            compact(
                {
                    "chat_id": row["session_id"],
                    "title": row["title"],
                    "workspace": row["workspace_name"],
                    "workspace_id": row["workspace_id"],
                    "state": state,
                    "unread": row["unread"] or None,
                    "engine": row["harness_id"],
                    "model": row["model"] or "default",
                    "last_message_at": timestamp(row["last_message_at"]),
                }
            )
        )
    page, meta = paginate(
        chats, limit=args.get("limit", 20), offset=args.get("offset", 0)
    )
    return {"chats": page, **meta}


@tool(
    ToolContract(
        "chat_list",
        title="List chats",
        read_only=True,
        input_schema=obj(
            {
                "workspace": string(
                    "Optional workspace ID or name to list only its chats."
                ),
                "state": enum(
                    ["running", "waiting_for_input", "idle", "unread"],
                    "Optional filter: agents still working, agents waiting for an "
                    "answer or permission, finished chats, or chats with unseen "
                    "replies.",
                ),
                "query": string("Optional case-insensitive filter on the chat title."),
                "limit": limit(20, 100),
                "offset": OFFSET,
            }
        ),
        description="""
            List chats (conversations with agents) across the user's workspaces,
            most recently active first. state tells whether the agent is running,
            waiting_for_input (it asked a question or needs a permission; answer
            with chat_respond) or idle. Read a chat with chat_read.
        """,
        tenancy=Tenancy(
            refs=("workspace",),
            merge=Merge("chats", sort_key="last_message_at", descending=True),
        ),
    )
)
async def chat_list(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List chats (the ``chat_list`` tool)."""
    return await sync_to_async(_list)(ctx, args)


@tool(
    ToolContract(
        "chat_read",
        title="Read chat",
        read_only=True,
        input_schema=obj(
            {
                "chat_id": CHAT_ID,
                "limit": integer(
                    "Number of most recent messages to return (default 10).",
                    minimum=1,
                    maximum=50,
                    default=10,
                ),
                "before": integer(
                    "Return messages before this index, for paging back (use "
                    "next_before from the previous response).",
                    minimum=0,
                ),
                "detail": enum(
                    ["concise", "full"],
                    "'concise' (default): message text plus one-line summaries of the "
                    "agent's steps. 'full': longer text, step IDs (part_id), "
                    "reasoning summaries and models.",
                    default="concise",
                ),
                "part_id": string(
                    "Load the full input and output of one step (a part_id from "
                    "detail='full') instead of the transcript."
                ),
                "wait_seconds": WAIT_SECONDS,
            },
            ("chat_id",),
        ),
        description="""
            Read a chat transcript: the most recent messages (user prompts and
            agent replies with the steps it took), the chat state (running,
            waiting_for_input, idle) and any questions or permission requests the
            agent is waiting on. Pass wait_seconds to wait for a running agent to
            finish first. Page back with before; inspect one step's full output
            with part_id.
        """,
        tenancy=ON_CHAT,
    )
)
async def chat_read(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Read chat (the ``chat_read`` tool)."""
    session, _workspace = await sync_to_async(_owned_chat)(ctx, args["chat_id"])
    if args.get("part_id"):
        return await sync_to_async(part_detail)(session, args["part_id"])
    await wait_for_chat(session.id, args.get("wait_seconds", 0))

    def build() -> dict[str, Any]:
        fresh, workspace = _owned_chat(ctx, args["chat_id"])
        page = TranscriptPage(
            limit=args.get("limit", 10),
            before=args.get("before"),
            detail=args.get("detail", "concise"),
        )
        return transcript(ctx, fresh, workspace, page)

    return await sync_to_async(build)()


def _start_schema(default_mode: str) -> JsonSchema:
    """Return chat_start's arguments; *default_mode* names the mode default."""
    return obj(
        {
            "workspace": string("Workspace ID or exact name the agent works in."),
            "prompt": string(
                "The task for the agent, written like a message to a colleague: "
                "goal, context, constraints and the expected result.",
                minLength=1,
            ),
            "title": string("Optional chat title (derived from the prompt otherwise)."),
            "engine": enum(
                ENGINES,
                "Agent engine: 'native' (default, OpenCuria agent), 'claude' "
                "(Claude Agent) or 'codex'. External engines must be connected "
                "(see opencuria_context).",
                default="native",
            ),
            "model": string("Model ID from model_list; omit for the engine default."),
            "reasoning_effort": string(
                "Reasoning effort from model_list.reasoning_efforts, e.g. 'high' "
                "or 'ultra' when supported. Omit for the engine/agent default."
            ),
            "mode": enum(
                ["build", "plan"],
                "'build' lets the agent change files and run commands; 'plan' "
                f"only investigates and proposes a plan. Default: {default_mode}.",
            ),
            "skills": string_list(
                "Skill IDs or names (skills of the user's plugins, see "
                "plugin_get) whose instructions the agent follows for this prompt."
            ),
            "wait_seconds": WAIT_SECONDS,
        },
        ("workspace", "prompt"),
    )


@tool(
    ToolContract(
        "chat_start",
        title="Start chat",
        input_schema=_start_schema("your own mode"),
        description="""
            Start a new chat: an agent begins working on the prompt inside the
            workspace (which must be running). The agent works asynchronously;
            pass wait_seconds to get its reply in this call, otherwise follow up
            with chat_read (wait_seconds) and chat_respond if it asks something.
        """,
        approval=_start_approval,
        tenancy=Tenancy(refs=("workspace",)),
        public=PublicVariant(input_schema=_start_schema("build")),
    )
)
async def chat_start(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Start chat (the ``chat_start`` tool)."""
    service = get_harness_service()
    mode = ctx.mode_for(args.get("mode"))

    def prepare() -> tuple[HarnessSession, resolve.VisibleWorkspace, list[str]]:
        workspace = resolve.workspace(
            ctx, args["workspace"], access=WorkspaceAccess.USE
        )
        _require_running_workspace(workspace)
        skill_ids = resolve.skill_ids(ctx, args.get("skills"))
        session = service.create_session(
            NewSession(
                workspace_id=workspace.id,
                organization_id=ctx.organization_id,
                prompt=args["prompt"],
                agent_name=mode,
                harness_id=args.get("engine", "native"),
                mode=mode,
                model=args.get("model", ""),
                reasoning_effort=args.get("reasoning_effort", ""),
                title=(args.get("title") or "").strip(),
                user_id=ctx.user.id,
            ),
        )
        return session, workspace, skill_ids

    session, workspace, skill_ids = await sync_to_async(prepare)()
    try:
        await service.start_run(
            session,
            args["prompt"],
            StartRunOptions(
                organization_id=ctx.organization_id,
                workspace_id=str(workspace.id),
                user_id=ctx.user.id,
                skill_ids=skill_ids,
            ),
        )
    except Exception:
        await ConversationService().discard_empty_chat(session)
        raise
    await wait_for_chat(session.id, args.get("wait_seconds", 0))

    def result() -> dict[str, Any]:
        fresh = ConversationService().get_session(session.id)
        data: dict[str, Any] = {"chat": chat_header(fresh, workspace)}
        if args.get("wait_seconds"):
            data.update(reply_since(session.id, 0))
        else:
            data["state"] = chat_state(fresh, pending_inputs(fresh))
            data["next_step"] = (
                "The agent is working. Call chat_read with wait_seconds to get "
                "its reply."
            )
        return data

    return await sync_to_async(result)()


@tool(
    ToolContract(
        "chat_send",
        title="Send message",
        input_schema=obj(
            {
                "chat_id": CHAT_ID,
                "prompt": string("The message to the agent.", minLength=1),
                "model": string(
                    "Switch the model for this and later turns (idle chats only)."
                ),
                "reasoning_effort": string(
                    "Switch reasoning effort (idle chats only). Use a value from "
                    "model_list.reasoning_efforts; omit to keep the current effort, "
                    "or pass an empty string to restore the engine/agent default."
                ),
                "mode": enum(["build", "plan"], "Switch the mode (idle chats only)."),
                "skills": string_list(
                    "Skill IDs or names whose instructions the agent follows for "
                    "this message only."
                ),
                "wait_seconds": WAIT_SECONDS,
            },
            ("chat_id", "prompt"),
        ),
        description="""
            Send a follow-up message to a chat. If the agent is idle, this starts
            a new turn. If it is still working, the message is delivered into its
            current turn and picked up at its next step (use this to correct or
            redirect it). Pass wait_seconds to get the reply in this call. To
            answer a question use chat_respond instead.
        """,
        approval=_send_approval,
        tenancy=ON_CHAT,
    )
)
async def chat_send(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Send message (the ``chat_send`` tool)."""
    plan = await sync_to_async(_plan_send)(ctx, args)
    session = plan.session
    delivery = "new_turn"
    if await sync_to_async(get_harness_service().is_running)(session.id):
        delivery = await _steer(ctx, args, plan)
    if delivery == "new_turn":
        current = await sync_to_async(_configure_turn)(ctx, args, plan)
        await get_harness_service().start_run(
            current,
            args["prompt"],
            StartRunOptions(
                organization_id=ctx.organization_id,
                workspace_id=str(current.workspace_id),
                user_id=ctx.user.id,
                skill_ids=plan.skill_ids,
            ),
        )
    await wait_for_chat(session.id, args.get("wait_seconds", 0))

    def result() -> dict[str, Any]:
        data: dict[str, Any] = {"chat_id": session.id, "delivery": delivery}
        if args.get("wait_seconds"):
            data.update(reply_since(session.id, plan.message_count))
        else:
            fresh = ConversationService().get_session(session.id)
            data["state"] = chat_state(fresh, pending_inputs(fresh))
            data["next_step"] = (
                "Call chat_read with wait_seconds to get the agent's reply."
            )
        return data

    return await sync_to_async(result)()


#: chat_send arguments that change the chat's settings (idle chats only).
_SETTINGS = frozenset({"model", "reasoning_effort", "mode"})


@dataclass(frozen=True)
class _SendPlan:
    """A checked chat_send: the chat, its messages so far and the prompt's skills."""

    session: HarnessSession
    workspace: resolve.WorkspaceLabel
    message_count: int
    skill_ids: list[str]


def _plan_send(ctx: ToolContext, args: dict[str, Any]) -> _SendPlan:
    """Check that the caller may prompt the chat and resolve the prompt's skills."""
    session, workspace = _owned_chat(ctx, args["chat_id"])
    _require_other_tree(ctx, session)
    ctx.mode_for(args.get("mode") or session.mode)
    try:
        SessionAccessService.require_user_promptable(session.parent_id)
    except ValueError:
        raise ToolError(
            "This is a subagent chat started by another agent; send messages to "
            f"its parent chat {session.parent_id} instead."
        ) from None
    try:
        SessionAccessService.require_external_owner(
            engine_id=getattr(session, "harness_id", "native"),
            owner_id=session.created_by_id,
            user_id=ctx.user.id,
        )
    except AuthenticationError:
        raise ToolError(
            "Only the user who started this chat can use its external engine "
            "connection."
        ) from None
    return _SendPlan(
        session=session,
        workspace=workspace,
        message_count=ConversationService().count_messages(session.id),
        skill_ids=resolve.skill_ids(ctx, args.get("skills")),
    )


async def _steer(ctx: ToolContext, args: dict[str, Any], plan: _SendPlan) -> str:
    """Deliver the message into the running turn; return the delivery kind.

    Returns ``new_turn`` when the run ended meanwhile.
    """
    if _SETTINGS & set(args):
        raise ToolError(
            "The agent is still working, so model, mode and effort "
            "cannot change now. Send the message without them (it is "
            "delivered into the running turn) or call chat_stop first."
        )
    try:
        await get_harness_service().steer_run(
            plan.session,
            args["prompt"],
            user_id=ctx.user.id,
            skill_ids=plan.skill_ids,
        )
    except ConflictError as exc:
        if exc.code != "no_active_run":
            raise
        return "new_turn"
    return "delivered_into_running_turn"


def _configure_turn(
    ctx: ToolContext, args: dict[str, Any], plan: _SendPlan
) -> HarnessSession:
    """Apply the requested settings before a new turn in a running workspace."""
    _require_running_workspace(
        resolve.workspace(ctx, str(plan.workspace.id), access=WorkspaceAccess.USE)
    )
    settings = SessionSettingsService()
    current = plan.session
    if args.get("mode"):
        current = settings.set_mode(current.id, args["mode"])
    if args.get("model"):
        current = settings.set_model(current.id, args["model"])
    if "reasoning_effort" in args:
        current = settings.set_reasoning_effort(current.id, args["reasoning_effort"])
    return current


@tool(
    ToolContract(
        "chat_respond",
        title="Answer agent request",
        input_schema=obj(
            {
                "chat_id": CHAT_ID,
                "request_id": string(
                    "request_id of the pending question from chat_read waiting_for_input."
                ),
                "answers": array(
                    {"type": "string"},
                    "For questions: one answer per question, in order. Use an "
                    "option label or free text; for multi-select questions join the "
                    "chosen labels with ', '.",
                ),
                "decline": boolean(
                    "For questions: decline to answer; the agent continues without "
                    "an answer."
                ),
                "wait_seconds": WAIT_SECONDS,
            },
            ("chat_id", "request_id"),
        ),
        description="""
            Answer a question an agent is waiting on (pass answers or decline).
            Pending questions and their request_id are listed under
            waiting_for_input by chat_read and chat_list. Permission requests
            are answered by the user in OpenCuria only. The agent resumes right
            away; pass wait_seconds to get its next reply.
        """,
        approval=_respond_approval,
        tenancy=ON_CHAT,
    )
)
async def chat_respond(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Answer agent request (the ``chat_respond`` tool)."""
    service = get_harness_service()

    def locate() -> tuple[Any, dict[str, Any], Any, int]:
        session, _workspace = _owned_chat(ctx, args["chat_id"])
        _require_other_tree(ctx, session)
        ctx.mode_for(session.mode)
        try:
            SessionAccessService.require_external_owner(
                engine_id=getattr(session, "harness_id", "native"),
                owner_id=session.created_by_id,
                user_id=ctx.user.id,
            )
        except AuthenticationError:
            raise ToolError(
                "Only the user who started this chat can use its external engine "
                "connection."
            ) from None
        request_id = str(args["request_id"]).strip()
        pending = {item["request_id"]: item for item in pending_inputs(session)}
        request = pending.get(request_id)
        if request is None:
            open_ids = ", ".join(pending) or "none"
            raise ToolError(
                f"No pending request {request_id} in this chat (open requests: "
                f"{open_ids}). It may have been answered already or the run "
                "ended; call chat_read to see the current state."
            )
        target = (
            ConversationService().get_session(uuid.UUID(request["subagent_chat_id"]))
            if request.get("subagent_chat_id")
            else session
        )
        count = ConversationService().count_messages(session.id)
        return session, request, target, count

    session, request, target, before_count = await sync_to_async(locate)()
    request_uuid = uuid.UUID(request["request_id"])
    if request["type"] == "permission":
        # Permission gates exist so a human approves; never the gated agents.
        raise ToolError(
            "This is a permission request. Only the user can approve or reject "
            "it, in OpenCuria; tell the user it is waiting."
        )
    if not args.get("decline") and not args.get("answers"):
        raise ToolError(
            "This is a question; pass answers (one per question) or decline=true."
        )
    await sync_to_async(InteractionAccessService().require_question_answerer)(
        request_uuid, ctx.user.id
    )
    outcome = await service.interactions.resolve_question(
        session=target,
        question_id=request_uuid,
        answers=list(args.get("answers") or []),
        reject=bool(args.get("decline")),
    )
    resolved = {"type": "question", "status": outcome["status"]}
    await wait_for_chat(session.id, args.get("wait_seconds", 0))

    def result() -> dict[str, Any]:
        data: dict[str, Any] = {"chat_id": session.id, "resolved": resolved}
        if args.get("wait_seconds"):
            data.update(reply_since(session.id, before_count))
        else:
            fresh = ConversationService().get_session(session.id)
            data["state"] = chat_state(fresh, pending_inputs(fresh))
        return data

    return await sync_to_async(result)()


@tool(
    ToolContract(
        "chat_stop",
        title="Stop agent",
        destructive=True,
        idempotent=True,
        input_schema=obj({"chat_id": CHAT_ID}, ("chat_id",)),
        description="""
            Stop the agent's current turn in a chat (including its subagents);
            pending questions are rejected and queued messages dropped. The chat
            and its history stay; continue later with chat_send. Stopping an idle
            chat is a no-op.
        """,
        tenancy=ON_CHAT,
    )
)
async def chat_stop(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Stop agent (the ``chat_stop`` tool)."""
    service = get_harness_service()
    session, _workspace = await sync_to_async(_other_chat)(ctx, args["chat_id"])
    was_running = await sync_to_async(is_running)(session)
    if was_running:
        await service.abort_run(session.id)
    return compact(
        {
            "chat_id": session.id,
            "stopped": was_running,
            "state": "idle",
            "note": None if was_running else "The agent was not running.",
        }
    )


@tool(
    ToolContract(
        "chat_delete",
        title="Delete chat",
        destructive=True,
        input_schema=obj({"chat_id": CHAT_ID}, ("chat_id",)),
        description="""
            Permanently delete a chat and its history; a running agent is stopped
            first. Files the agent changed in the workspace are not reverted.
        """,
        tenancy=ON_CHAT,
    )
)
async def chat_delete(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Delete chat (the ``chat_delete`` tool).

    Its starter deletes it, and so do members who manage its workspace.
    """

    def removable() -> HarnessSession:
        session, _workspace = _other_chat(ctx, args["chat_id"])

        def manages_workspace() -> bool:
            try:
                _owned_chat(ctx, args["chat_id"], WorkspaceAccess.MANAGE)
            except ToolError:
                return False
            return True

        try:
            SessionAccessService.require_removal(
                session, user_id=ctx.user.id, manages_workspace=manages_workspace
            )
        except AuthenticationError as exc:
            raise ToolError(f"{exc.message}.") from None
        return session

    session = await sync_to_async(removable)()
    await get_harness_service().delete_session(session.id)
    return {"chat_id": session.id, "title": session.title, "deleted": True}

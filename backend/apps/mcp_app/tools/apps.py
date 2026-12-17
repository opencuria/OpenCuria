"""App tools: send an Expo app built in the workspace to the user's phone."""

from __future__ import annotations

import inspect
from typing import Any

from asgiref.sync import sync_to_async

from apps.harness.access.base import RunnerAccessorError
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
from apps.mcp_app.results import compact, paginate
from apps.mcp_app.schema import OFFSET, JsonSchema, limit, obj, string
from apps.mobile_apps.runtime import app_runtime
from apps.mobile_apps.services.export import MAX_NOTES_CHARS, ExportError
from apps.mobile_apps.services.published_apps import AppService, PublishRequest
from common.exceptions import ServiceError
from common.workspace_sharing import WorkspaceAccess

TOOLS: list[ToolSpec] = []
tool = registrar(TOOLS)

_RUNTIME = app_runtime()
_SDK = _RUNTIME.sdk_major


def _platforms(sizes: dict[str, int]) -> list[str]:
    return sorted(sizes)


def _publish_schema(*, public: bool) -> JsonSchema:
    """Return app_publish's arguments; outside OpenCuria they name the workspace."""
    where = "the workspace" if public else "this workspace"
    fields: dict[str, JsonSchema] = {
        "project_path": string(
            f"Expo project directory in {where} (absolute or relative to "
            "/workspace), e.g. '/workspace/todo-app'."
        ),
        "output_dir": string(
            "Directory `npx expo export` wrote, relative to project_path "
            "(default 'dist')."
        ),
        "notes": string(
            "What is new in this version, shown to the user "
            f"(max {MAX_NOTES_CHARS} characters).",
            maxLength=MAX_NOTES_CHARS,
        ),
    }
    if not public:
        return obj(fields, ("project_path",))
    workspace = string("Workspace ID or name that holds the built Expo project.")
    return obj({"workspace": workspace, **fields}, ("workspace", "project_path"))


#: What an Expo app needs to run in the OpenCuria app, for agents and clients.
_PUBLISH_DETAILS = inspect.cleandoc(f"""
    The user installs it under Apps and runs it inside OpenCuria
    like in Expo Go, also offline. Publishing the same Expo slug again
    offers the installed app an update. The user sees the Expo config's
    name and icon.
    Requirements: Expo SDK {_SDK}; start new projects with
    `npx create-expo-app@latest <dir> --template blank-typescript@sdk-{_SDK}`
    and add dependencies with `npx expo install`. Native modules: Expo
    Go's, except expo-image, expo-sqlite, expo-notifications, expo-gl,
    expo-print, expo-media-library, expo-contacts, expo-sms,
    expo-mail-composer, expo-intent-launcher, expo-video-thumbnails, Skia
    and react-native-view-shot; publishing warns about any other native
    dependency. Custom native code and config plugins do not run.
    Backends: the app reaches a server in its workspace as
    `http://<process>.opencuria.local` (fetch, WebSocket, images), where
    <process> is the lowercase name of a process_start(for_user=true)
    process. OpenCuria starts the process and workspace on demand and
    uses the port it listens on (`:<port>` picks one); such requests
    need the phone online.
    Feedback: the user can record themselves using the app while talking;
    the chat then gets a timeline.md with timestamped speech, taps,
    screenshots and the app's logs. Give interactive elements a testID so
    it names what was tapped.
""")
#: How to build before publishing.
_BUILD_FIRST = "`npx expo export --platform android --platform ios`"


@tool(
    ToolContract(
        "app_publish",
        title="Publish app",
        input_schema=_publish_schema(public=False),
        description=(
            "Send an Expo app you built in this workspace to the user's OpenCuria\n"
            f"mobile app. {_PUBLISH_DETAILS}\n"
            f"Build first, in project_path:\n{_BUILD_FIRST}"
        ),
        tenancy=Tenancy(refs=("workspace",)),
        public=PublicVariant(
            description=(
                "Send an Expo app an agent built in a workspace to the user's\n"
                f"OpenCuria mobile app. {_PUBLISH_DETAILS}\n"
                f"Build first, in project_path in the workspace:\n{_BUILD_FIRST}"
            ),
            input_schema=_publish_schema(public=True),
        ),
    )
)
async def app_publish(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Publish app (the ``app_publish`` tool)."""
    if "workspace" in args:
        workspace = await sync_to_async(resolve.workspace)(
            ctx, args["workspace"], access=WorkspaceAccess.USE
        )
        workspace_id = workspace.id
    elif ctx.workspace_id is not None:
        workspace_id = ctx.workspace_id
    else:
        raise ToolError("Pass workspace: the workspace that holds the project.")
    try:
        result = await AppService().publish(
            PublishRequest(
                owner_id=ctx.user.id,
                organization_id=ctx.organization_id,
                workspace_id=workspace_id,
                project_path=args["project_path"],
                output_dir=args.get("output_dir") or "dist",
                notes=args.get("notes") or "",
            )
        )
    except ExportError as exc:
        raise ToolError(str(exc)) from exc
    except (RunnerAccessorError, ServiceError) as exc:
        message = getattr(exc, "message", None) or str(exc)
        raise ToolError(
            f"Could not read the build from the workspace: {message}"
        ) from exc

    def describe() -> dict[str, Any]:
        version = result.version
        sizes = AppService().version_sizes(version)
        return compact(
            {
                "app_id": version.app_id,
                "version_id": version.id,
                "name": version.app.name,
                "slug": version.app.slug,
                "version": version.number,
                "version_name": version.version_name,
                "platforms": _platforms(sizes),
                "warnings": list(result.warnings),
                "next": (
                    "Tell the user to install it from Apps in the OpenCuria mobile app."
                    if version.number == 1
                    else "The user's installed copy offers this update under Apps."
                ),
            }
        )

    return await sync_to_async(describe)()


@tool(
    ToolContract(
        "app_list",
        title="List apps",
        read_only=True,
        input_schema=obj({"limit": limit(20, 100), "offset": OFFSET}),
        description="""
            List the Expo apps published to the user, newest first, with their
            latest version, Expo slug and the workspace and project path that
            hold their source. Use it to find an app's project before updating it.
        """,
        tenancy=Tenancy(merge=Merge("apps", sort_key="published_at", descending=True)),
    )
)
async def app_list(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List apps (the ``app_list`` tool)."""

    def build() -> dict[str, Any]:
        listings = AppService().list_apps(
            organization_id=ctx.organization_id, owner_id=ctx.user.id
        )
        page, meta = paginate(
            listings, limit=args.get("limit", 20), offset=args.get("offset", 0)
        )
        items = []
        for listing in page:
            app, version = listing.app, listing.latest
            items.append(
                compact(
                    {
                        "app_id": app.id,
                        "name": app.name,
                        "slug": app.slug,
                        "version": version.number if version else None,
                        "version_name": version.version_name if version else None,
                        "published_at": version.created_at if version else None,
                        "platforms": (
                            _platforms(listing.platforms(version)) if version else []
                        ),
                        "workspace": app.workspace.name if app.workspace else None,
                        "workspace_id": app.workspace_id,
                        "project_path": app.project_path,
                    }
                )
            )
        return {
            "apps": items,
            **meta,
            "runtime": {
                "expo_sdk": _RUNTIME.sdk_version,
                "react_native": _RUNTIME.react_native_version,
            },
        }

    return await sync_to_async(build)()

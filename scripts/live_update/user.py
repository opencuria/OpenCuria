"""Somebody who works with OpenCuria: accounts, a workspace, and chats with agents."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Literal, cast

from live_update import guest
from live_update.api import Api, Json
from live_update.model.script import Script
from live_update.model.server import CODEX_MODEL, NATIVE_MODEL
from live_update.tools import expect, wait_for

Engine = Literal["native", "claude", "codex"]
ENGINES: tuple[Engine, ...] = ("native", "claude", "codex")

#: The model of each engine; the CLI of Claude knows its own ones.
MODELS: Mapping[Engine, str] = {
    "native": f"openrouter/{NATIVE_MODEL}",
    "claude": "",
    "codex": f"openrouter/{CODEX_MODEL}",
}
#: Seconds an image and a workspace may take, virtual machines in one included.
_BUILD = 1500
_BOOT = 420
#: What the virtual machine of the workspace gets.
_SIZE = {"qemu_vcpus": 2, "qemu_memory_mb": 2048, "qemu_disk_size_gb": 20}


class User:
    """What the test does through the API, as the web app does it."""

    def __init__(self, api: Api) -> None:
        self.api = api
        self.workspace = ""

    def settle(self, model: str) -> None:
        """Create an organization and connect the engines to the stand-in *model*."""
        organization = self.api.post("/organizations/", {"name": "Live update"})
        self.api.account.organization = str(organization["id"])
        # The stand-in asks for no key; both only have to look like one.
        openrouter = {"api_key": "sk-or-stand-in", "base_url": f"{model}/v1"}
        claude = {"token": "sk-ant-stand-in", "auth_type": "api_token"}
        for provider, account in ("openrouter", openrouter), ("claude-agent", claude):
            made = self.api.post(f"/provider-config/accounts/{provider}/", account)
            choice = {"account_id": made["id"]}
            self.api.call("PUT", f"/provider-config/selection/{provider}/", choice)

    def runner(self) -> Json:
        """Return the runner of this machine once it is connected."""

        def look() -> Json | None:
            online = [r for r in self.api.rows("/runners/") if r["status"] == "online"]
            return online[0] if online else None

        return wait_for(
            "the runner online", look, 120, seen=lambda: self.api.rows("/runners/")
        )

    def image(self, model: str) -> str:
        """Build the image of the workspace and return the version to use."""
        made = self.api.post("/image-definitions/", guest.definition(model))
        builds = f"/image-definitions/{made['id']}/runner-builds/"
        runner = str(self.runner()["id"])
        self.api.post(builds, {"runner_id": runner, "activate": True})

        def look() -> str:
            build = self.api.rows(builds)[0]
            failed = str(build["status"]) in {"failed", "error"}
            log = self.api.get(f"{builds}{runner}/log/") if failed else {}
            expect(not failed, "a workspace image", str(log)[-3000:])
            return str(build["image_instance_id"] or "")

        return wait_for(
            "a workspace image",
            look,
            _BUILD,
            seen=lambda: self.api.rows(builds),
            every=3,
        )

    def create_workspace(self, image: str) -> str:
        """Create a workspace and return its id once it runs."""
        runner = self.runner()["id"]
        order: Json = {"name": "live", "image_instance_id": image, "runner_id": runner}
        made = self.api.post("/workspaces/", {**order, **_SIZE})
        self.workspace = str(made["workspace_id"])
        self.wait_for_workspace()
        return self.workspace

    def wait_for_workspace(self, status: str = "running", *, told: str = "") -> Json:
        """Wait until the workspace has *status*, and the user is *told* so much of it."""
        path = f"/workspaces/{self.workspace}/"

        def look() -> Json | None:
            seen = self.api.get(path)
            expect(seen["status"] != "failed", "a workspace", seen)
            settled = seen["active_operation"] is None and seen["status"] == status
            known = told in str(seen["lifecycle_diagnostic"])
            return seen if settled and known else None

        name = f"a workspace that is {status}, {told!r} told to the user"
        return wait_for(name, look, _BOOT, seen=lambda: self.api.get(path))

    def click(self, button: Literal["stop", "resume"]) -> None:
        """Stop or start the workspace."""
        self.api.call("POST", f"/workspaces/{self.workspace}/{button}/")

    # -- chats ---------------------------------------------------------------------

    def chat(
        self, engine: Engine, script: Script, *, mode: str = "build", key: str = ""
    ) -> str:
        """Start a chat with a message and return the session."""
        order: Json = {
            "prompt": script.prompt,
            "harness_id": engine,
            "model": MODELS[engine],
            "mode": mode,
            "client_message_id": key or str(uuid.uuid4()),
        }
        path = f"/workspaces/{self.workspace}/harness/sessions/"
        return str(self.api.post(path, order)["id"])

    def say(self, session: str, script: Script, key: str) -> None:
        """Send another message; the *key* lets it arrive twice."""
        body: Json = {"prompt": script.prompt, "client_message_id": key}
        self.api.post(f"/harness/sessions/{session}/message", body)

    def steer(self, session: str, word: str) -> None:
        """Send a message into a run that the model has to hear."""
        body: Json = {"prompt": f"STEER {word}", "client_message_id": str(uuid.uuid4())}
        self.api.post(f"/harness/sessions/{session}/steer", body)

    def abort(self, session: str) -> None:
        """Stop a run."""
        self.api.post(f"/harness/sessions/{session}/abort")

    def allow(self, session: str, request: str) -> None:
        """Allow what an agent asked to do."""
        path = f"/harness/sessions/{session}/permissions/{request}"
        self.api.post(path, {"response": "once"})

    def answer(self, session: str, request: str, words: str) -> None:
        """Answer the question of an agent."""
        path = f"/harness/sessions/{session}/questions/{request}"
        self.api.post(path, {"answers": [words]})

    def timeline(self, session: str) -> Json:
        """Read a chat."""
        return self.api.get(f"/harness/sessions/{session}/timeline")

    def schedule(self, engine: Engine, script: Script) -> str:
        """Let a prompt run every minute and return the task."""
        made = self.api.post(
            "/scheduled-tasks/",
            {
                "name": "every minute",
                "prompt": script.prompt,
                "workspace_id": self.workspace,
                "harness_id": engine,
                "model": MODELS[engine],
                "recurrence": "cron",
                "cron_expression": "* * * * *",
                "timezone_name": "UTC",
            },
        )
        return str(made["id"])

    def occurrences(self, task: str) -> list[Json]:
        """Return the runs of a scheduled task."""
        return self.api.rows(f"/scheduled-tasks/{task}/runs/")

    def stop_schedule(self, task: str) -> None:
        """Let a scheduled task start nothing any more."""
        self.api.call("PATCH", f"/scheduled-tasks/{task}/", {"enabled": False})


def answers_of(timeline: Json) -> list[Json]:
    """Return the messages of the agent in a chat."""
    messages = cast("list[Json]", timeline["messages"])
    return [message for message in messages if message["role"] == "assistant"]

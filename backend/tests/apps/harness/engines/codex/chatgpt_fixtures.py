"""ChatGPT's backend as the pinned app-server calls it, served on loopback."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

from aiohttp import web

from apps.harness.contracts.runs import NewSession
from apps.harness.engines.codex.catalog import DEFAULT_CODEX_MODEL
from apps.harness.engines.codex.configuration import CodexSettings, runtime_settings

ACCOUNT = "loopback-account"


def access_token() -> str:
    """Return a token the app-server reads the account from; nobody signed it."""

    def part(value: dict[str, Any]) -> str:
        encoded = base64.urlsafe_b64encode(json.dumps(value).encode())
        return encoded.rstrip(b"=").decode()

    account = {
        "chatgpt_account_id": ACCOUNT,
        "chatgpt_plan_type": "plus",
        "chatgpt_user_id": "loopback-user",
    }
    claims = {
        "exp": int(time.time()) + 86400,
        "https://api.openai.com/auth": account,
    }
    return ".".join([part({"alg": "none"}), part(claims), "unsigned"])


class ChatGptBackend:
    """Answers the model's requests from a script and says what is used up."""

    def __init__(self) -> None:
        self.access = access_token()
        #: The answers to the requests of the chat's model, in turn.
        self.script: list[web.Response] = []
        self.requests: list[dict[str, Any]] = []
        #: When the five-hour window, now used up, resets; None: it is not told.
        self.resets_at: int | None = None

    def application(self) -> web.Application:
        """Return the endpoints; the app-server goes on without any other."""
        app = web.Application()
        app.router.add_get("/backend-api/wham/accounts/check", self._accounts)
        app.router.add_get("/backend-api/wham/usage", self._usage)
        # Without a WebSocket the app-server sends plain requests.
        app.router.add_get("/v1/responses", self._no_websocket)
        app.router.add_post("/v1/responses", self._responses)
        return app

    @staticmethod
    def limit_reached() -> web.Response:
        """Return how ChatGPT refuses a request once the usage limit is reached."""
        error = {
            "type": "usage_limit_reached",
            "message": "The usage limit has been reached",
            "plan_type": "plus",
        }
        return web.json_response({"error": error}, status=429)

    async def _accounts(self, request: web.Request) -> web.Response:
        workspace = {
            "id": ACCOUNT,
            "name": "Loopback",
            "workspace_backend_origin": f"http://{request.host}",
            "account_routing_override": "NO_CONSTRAINT",
        }
        return web.json_response(
            {"accounts": [workspace], "default_account_id": ACCOUNT}
        )

    async def _usage(self, _request: web.Request) -> web.Response:
        def window(percent: int, seconds: int, reset: int) -> dict[str, int]:
            return {
                "used_percent": percent,
                "limit_window_seconds": seconds,
                "reset_after_seconds": 60,
                "reset_at": reset,
            }

        limits = self.resets_at and {
            "allowed": False,
            "limit_reached": True,
            "primary_window": window(100, 18000, self.resets_at),
            # Resets later, but there is still something left of it.
            "secondary_window": window(40, 604800, self.resets_at + 400000),
        }
        return web.json_response(
            {
                "plan_type": "plus",
                "user_id": "loopback-user",
                "account_id": ACCOUNT,
                "rate_limit": limits,
                "credits": None,
            }
        )

    async def _no_websocket(self, _request: web.Request) -> web.Response:
        return web.Response(status=426)

    async def _responses(self, request: web.Request) -> web.Response:
        body = await request.json()
        if body["model"] != DEFAULT_CODEX_MODEL.split("/", 1)[1]:
            # What the app-server does on its own, such as its memory.
            return web.Response(status=404)
        self.requests.append(body)
        return self.script.pop(0)


def settings_for(port: int) -> Any:
    """Return ``runtime_settings`` with the addresses of the loopback backend."""

    def settings(auth: Any, model: str, **more: Any) -> tuple[CodexSettings, str, str]:
        found, provider, wire_model = runtime_settings(auth, model, **more)
        found |= {
            "chatgpt_base_url": f"http://127.0.0.1:{port}/backend-api/",
            # Another host: the app-server takes a workspace's own backend by HTTPS only.
            "openai_base_url": f"http://localhost:{port}/v1",
            "features.enable_request_compression": False,
        }
        return found, provider, wire_model

    return settings


def chatgpt_session(data: Any) -> Any:
    """Create a chat on the ChatGPT account."""
    return data.service.create_session(
        NewSession(
            workspace_id=data.workspace.id,
            organization_id=data.workspace.organization_id,
            user_id=data.workspace.created_by_id,
            prompt="Local test",
            harness_id="codex",
        ),
    )

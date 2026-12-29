"""Native Codex MCP exposure with OpenCuria's ordinary authorized dispatcher.

The workspace relay only transports bounded JSON lines over a private Unix
socket. Discovery, tool execution, permissions and lifecycle remain backend-owned.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import PurePosixPath
from typing import Any

import structlog

from apps.harness.access.base import WorkspaceAccessor, WorkspaceByteStream
from apps.harness.access.guest import guest_of
from apps.harness.access.process_launch import ProcessStreamLaunch

log = structlog.get_logger(__name__)

MAX_LINE = 8 * 1024 * 1024
#: Seconds a call waits until the chat knows who makes it: as long as what Codex
#: reported before may take, with a slow database too.
CLAIM_SECONDS = 60.0
#: Name of the relay's ``mkdtemp(prefix="opencuria-mcp-")`` socket directory.
_RELAY_DIRECTORY = re.compile(r"opencuria-mcp-[a-z0-9_]+")
_RELAY_FAILED = {"code": -32603, "message": "Managed MCP request failed"}
_RUN_ENDED = {"isError": True, "content": [{"type": "text", "text": "Agent run ended"}]}
#: Dispatches one relayed call through the run's managed tool invoker.
ManagedInvoke = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
#: A native call's identity: thread, turn and provider call id.
CallKey = tuple[str, str, str]

# A disposable workspace process, owned by the same runner lease as Codex.
# No project file, listening network port or provider credential is required.
RELAY_SERVER = r"""
import asyncio,json,os,shutil,sys,tempfile,uuid
async def main():
 directory=tempfile.mkdtemp(prefix="opencuria-mcp-")
 path=directory+"/rpc"
 pending={}
 clients=set()
 def emit(value):
  sys.stdout.write(json.dumps(value)+"\n");sys.stdout.flush()
 async def accept(reader,writer):
  clients.add(writer)
  try:
   while line:=await reader.readline():
    request=json.loads(line)
    key=uuid.uuid4().hex
    future=asyncio.get_running_loop().create_future()
    pending[key]=future
    emit({"id":key,"request":request})
    try:
     response=await future
     if response is not None:
      writer.write((json.dumps(response)+"\n").encode());await writer.drain()
    finally:pending.pop(key,None)
  finally:
   clients.discard(writer);writer.close();await writer.wait_closed()
 server=await asyncio.start_unix_server(accept,path,limit=8388608)
 emit({"ready":path})
 try:
  loop=asyncio.get_running_loop()
  while line:=await loop.run_in_executor(None,sys.stdin.buffer.readline,8388609):
   if len(line)>8388608:raise ValueError("oversized response")
   reply=json.loads(line)
   future=pending.get(reply["id"])
   if future is not None and not future.done():future.set_result(reply.get("response"))
 finally:
  server.close()
  for future in pending.values():future.cancel()
  for writer in clients:writer.close()
  await server.wait_closed()
  shutil.rmtree(directory)
asyncio.run(main())
"""

RELAY_CLIENT = r"""
import os,socket,sys,threading
connection=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
connection.connect(sys.argv[1])
def send():
 try:
  while data:=os.read(0,65536):connection.sendall(data)
 finally:
  try:connection.shutdown(socket.SHUT_WR)
  except OSError:pass
threading.Thread(target=send,daemon=True).start()
while data:=connection.recv(65536):
 sys.stdout.buffer.write(data);sys.stdout.buffer.flush()
"""


def relay_socket_path(value: object) -> str:
    """Validate the socket path the relay reports: ``<tmp>/<mkdtemp dir>/rpc``.

    The relay creates its directory with ``tempfile.mkdtemp`` in the guest's
    ``/tmp`` (its environment is empty); anything else, including traversal
    segments, is rejected before the path reaches the Codex configuration.
    """
    text = str(value)
    parts = PurePosixPath(text).parts
    if (
        len(parts) != 4
        or parts[:2] != ("/", "tmp")
        or _RELAY_DIRECTORY.fullmatch(parts[2]) is None
        or parts[3] != "rpc"
    ):
        raise ValueError("Managed MCP relay returned an invalid socket path")
    return text


class ManagedMcpBridge:
    """Expose one managed server directly, retaining all dispatch gates."""

    def __init__(
        self,
        schemas: list[dict[str, Any]],
        invoke: ManagedInvoke,
        names: dict[str, str] | None = None,
    ) -> None:
        self.schemas = schemas
        self.invoke = invoke
        self.names = names or {item["name"]: item["name"] for item in schemas}
        self.stream: WorkspaceByteStream | None = None
        self.task: asyncio.Task[None] | None = None
        self.tail = bytearray()

    @property
    def _relay(self) -> WorkspaceByteStream:
        """Return the started relay process stream."""
        if self.stream is None:
            raise RuntimeError("Managed MCP relay is not started")
        return self.stream

    async def _receive(self) -> dict[str, Any]:
        """Read exactly one bounded relay message without losing buffered data."""
        while b"\n" not in self.tail:
            chunk = await self._relay.receive()
            if not chunk:
                raise RuntimeError("Managed MCP relay disconnected")
            self.tail.extend(chunk)
            if len(self.tail) > MAX_LINE:
                raise ValueError("Managed MCP relay response exceeds limit")
        line, _, remainder = self.tail.partition(b"\n")
        self.tail[:] = remainder
        return json.loads(line)

    async def start(
        self, accessor: WorkspaceAccessor, cwd: str, owner: dict[str, str]
    ) -> dict[str, Any]:
        """Start the owned relay and return the native Codex MCP configuration.

        The relay runs under the guest's POSIX shell environment; Codex spawns
        the client itself, so it gets the guest's native path to that Python.
        """
        self.stream = await accessor.open_process(
            ProcessStreamLaunch(
                ["/usr/bin/python3", "-I", "-u", "-c", RELAY_SERVER],
                cwd,
                {},
                owner=owner,
                process_profile="helper",
            )
        )
        ready = await asyncio.wait_for(self._receive(), 10)
        path = relay_socket_path(ready.get("ready", ""))
        self.task = asyncio.create_task(self._serve())
        return {
            "command": guest_of(accessor).native_python,
            "args": ["-I", "-u", "-c", RELAY_CLIENT, path],
            "omit_tools_from": ["code_mode", "deferred"],
            "startup_timeout_sec": 15,
            "tool_timeout_sec": 2_147_500,
            # The shared OpenCuria dispatcher owns approvals, including plan mode.
            "default_tools_approval_mode": "approve",
            "tools": {
                item["name"]: {"approval_mode": "approve", "output_token_limit": 25000}
                for item in self.schemas
            },
        }

    async def _serve(self) -> None:
        """Process discovery and invoke requests under the backend's live policy."""
        while True:
            envelope = await self._receive()
            request = envelope["request"]
            identifier = request.get("id")
            response = (
                None if identifier is None else await self._respond(identifier, request)
            )
            data = (
                json.dumps({"id": envelope["id"], "response": response}) + "\n"
            ).encode()
            if len(data) > MAX_LINE:
                raise ValueError("Managed MCP result exceeds limit")
            for offset in range(0, len(data), 64 * 1024):
                await self._relay.send(data[offset : offset + 64 * 1024])

    async def _respond(
        self, identifier: object, request: dict[str, Any]
    ) -> dict[str, Any]:
        """Answer one JSON-RPC request; a failed request never ends the relay."""
        try:
            result = await self._isolated_request(request)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Relay boundary: the parent and other agents keep using the relay.
            log.warning(
                "codex_managed_mcp_request_failed", exc_info=True, secret_safe=True
            )
            return {"jsonrpc": "2.0", "id": identifier, "error": _RELAY_FAILED}
        return {"jsonrpc": "2.0", "id": identifier, "result": result}

    async def _isolated_request(self, request: dict[str, Any]) -> dict[str, Any]:
        """Run one request in its own task so a child-scope exit only ends it."""
        operation = asyncio.create_task(self._request(request))
        try:
            return await operation
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            return _RUN_ENDED

    async def _request(self, request: dict[str, Any]) -> dict[str, Any]:
        """Keep the native MCP surface small; never expose internal tools."""
        method = request.get("method")
        if method == "initialize":
            return {
                "protocolVersion": request["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "opencuria-managed-tools", "version": "1"},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.schemas}
        if method == "tools/call":
            return await self._call(request.get("params") or {})
        raise ValueError("Unsupported managed MCP method")

    async def _call(self, params: dict[str, Any]) -> dict[str, Any]:
        """Dispatch one ``tools/call`` with the native call's identity."""
        if params.get("name") not in {item["name"] for item in self.schemas}:
            return {
                "isError": True,
                "content": [{"type": "text", "text": "Unknown tool"}],
            }
        metadata = params.get("_meta") or {}
        turn = metadata.get("x-codex-turn-metadata") or {}
        if not isinstance(turn, dict):
            raise TypeError("Invalid native MCP turn identity")
        return await self.invoke(
            {
                "tool": self.names[params["name"]],
                "arguments": params.get("arguments", {}),
                "callId": "mcp_" + uuid.uuid4().hex,
                "sourceCallId": metadata.get("callId", ""),
                "sourceThreadId": turn.get("thread_id", ""),
                "sourceTurnId": turn.get("turn_id", ""),
            }
        )

    async def close(self) -> None:
        """Cancel pending dispatch before closing the runner-owned relay stream."""
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.stream:
            try:
                await self.stream.send_eof()
                await asyncio.wait_for(self.stream.wait_closed(), 3)
            finally:
                await asyncio.wait_for(self.stream.aclose(), 10)


class ManagedMcpCalls:
    """Attribute native MCP calls to the Codex thread, turn and tool that made them.

    Provider call IDs may repeat across threads, so a call is keyed by its
    native thread, turn and call ID. A child thread's call is dispatched only
    after the root sink admitted that child (its scope is ready).
    """

    MAX_CONTEXTS = 4096

    def __init__(self) -> None:
        self.contexts: dict[CallKey, dict[str, str]] = {}
        self.used: set[CallKey] = set()
        self.scopes_ready: set[str] = set()
        #: Turns of children that are over: thread and turn.
        self.scopes_over: set[tuple[str, str]] = set()
        self.changed = asyncio.Event()

    def reset(self) -> None:
        """Forget every call and scope of the previous turn."""
        self.contexts.clear()
        self.used.clear()
        self.scopes_ready.clear()
        self.scopes_over.clear()

    def observe(self, params: dict[str, Any], call_id: str, tool_name: str) -> None:
        """Record a started native call of the registered *tool_name*."""
        if len(self.contexts) >= self.MAX_CONTEXTS:
            raise ValueError("Managed MCP call context limit reached")
        thread = str(params.get("threadId") or "")
        turn = str(params.get("turnId") or "")
        self.contexts[(thread, turn, call_id)] = {
            "threadId": thread,
            "turnId": turn,
            "tool": tool_name,
        }
        self.changed.set()

    def scope_started(self, scope: str) -> None:
        """Mark a child scope (``thread`` or ``thread:turn``) as admitted."""
        self.scopes_ready.add(scope)
        self.changed.set()

    def scope_finished(self, thread: str, turn_id: str) -> None:
        """Close a finished child's scopes."""
        self.scopes_ready.discard(thread)
        self.scopes_ready.discard(f"{thread}:{turn_id}")
        self.scopes_over.add((thread, turn_id))
        self.changed.set()

    async def claim(
        self, params: dict[str, Any], root_thread: Callable[[], str]
    ) -> dict[str, str]:
        """Return the observed context of a relayed call exactly once."""
        source = _source_key(params)
        async with asyncio.timeout(CLAIM_SECONDS):
            while (context := self._admitted(source, root_thread())) is None:
                self.changed.clear()
                await self.changed.wait()
        if source in self.used:
            raise RuntimeError("Managed MCP call was already dispatched")
        if params.get("tool") != context["tool"]:
            raise RuntimeError("Managed MCP call identity does not match its tool")
        self.used.add(source)
        return context

    def _admitted(self, source: CallKey, root_thread: str) -> dict[str, str] | None:
        """Return the context of a call whose agent the chat knows, else None."""
        thread, turn, _ = source
        if (thread, turn) in self.scopes_over:
            raise RuntimeError("The agent that made this call has ended")
        if thread == root_thread or not self.scopes_ready.isdisjoint(
            {thread, f"{thread}:{turn}"}
        ):
            return self.contexts.get(source)
        return None


def _source_key(params: dict[str, Any]) -> CallKey:
    """Return the native identity a relayed call carries, or fail closed."""
    thread, turn, call = (
        params.get(key) for key in ("sourceThreadId", "sourceTurnId", "sourceCallId")
    )
    if not (
        isinstance(thread, str) and isinstance(turn, str) and isinstance(call, str)
    ) or any(not value or len(value) > 256 for value in (thread, turn, call)):
        raise RuntimeError("Managed MCP request lacks native call identity")
    return thread, turn, call

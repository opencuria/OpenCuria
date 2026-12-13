"""Stand-in for the Linux desktop driver (native/linux.py) in runtime tests.

testUtils.runtimeFolder copies it next to a bundled runtime module as linux.py.
It answers JSON lines like the real driver and appends every request to
requests.jsonl next to itself. The operation picks a behaviour; launch_app
names it in its `app` argument, the one value agent code passes freely.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from typing import Any, Dict

# typing.Dict: the alias is evaluated at import, and dict[...] needs 3.9.
Request = Dict[str, Any]

HERE = os.path.dirname(os.path.abspath(__file__))
ENVIRONMENT = (
    "PATH",
    "DISPLAY",
    "XAUTHORITY",
    "DBUS_SESSION_BUS_ADDRESS",
    "OPENCURIA_CUA_GENERATION",
    "OPENCURIA_CUA_MAX_DIMENSION",
)


def send(text: str) -> None:
    """Write raw output and flush it at once."""
    sys.stdout.write(text)
    sys.stdout.flush()


def answer(reply: dict[str, Any]) -> None:
    """Write one reply line."""
    send(json.dumps(reply) + "\n")


def succeed(request: Request, output: object) -> None:
    """Answer a request with its output."""
    answer({"id": request["id"], "ok": True, "output": output})


def fail(request: Request, args: dict[str, Any]) -> None:
    """Answer a request with the error its arguments describe."""
    reply = {"id": request["id"], "ok": False, "error": args.get("error", "failed")}
    reply.update({key: args[key] for key in ("code", "effect_status") if key in args})
    answer(reply)


def pause(seconds: float) -> None:
    """Answer late, like a slow driver (this fake serves one request at a time)."""
    threading.Event().wait(seconds)


def split(request: Request) -> None:
    """Answer in two writes, after a stray reply and one without an id."""
    answer({"id": request["id"] + 1000, "ok": True, "output": {}})
    answer({"ok": True, "output": {}})
    line = json.dumps({"id": request["id"], "ok": True, "output": {"split": True}})
    send(line[:10])
    pause(0.05)
    send(line[10:] + "\n")


def echo(request: Request) -> None:
    """Answer with the request and this process' id."""
    succeed(request, {"op": request["op"], "args": request["args"], "pid": os.getpid()})


def behaviour(request: Request) -> str:
    """Name the behaviour a request asks for."""
    args = request["args"]
    if request["op"] == "launch_app":
        return args.get("app", "echo")
    if request["op"] == "end" and os.path.exists(os.path.join(HERE, "fail-end")):
        return "fail"
    return request["op"]


def handle(request: Request) -> None:
    """Answer one request; `later` requests are answered after the next one."""
    args = request["args"]
    name = behaviour(request)
    if name == "environment":
        succeed(request, {key: os.environ.get(key) for key in ENVIRONMENT})
    elif name == "fail":
        fail(request, args)
    elif name == "garbage":
        send("not json\n")
    elif name == "array":
        send("[1]\n")
    elif name == "scalar":
        answer({"id": request["id"], "ok": True, "output": "text"})
    elif name == "flood":
        send("x" * (7 * 1024 * 1024))
    elif name == "exit":
        sys.exit(3)
    elif name == "split":
        split(request)
    elif name == "slow":
        pause(0.5)
        echo(request)
    else:
        echo(request)


def main() -> None:
    """Serve requests until stdin closes."""
    held: list[Request] = []
    with open(os.path.join(HERE, "requests.jsonl"), "a") as log:
        for line in sys.stdin:
            request = json.loads(line)
            log.write(line)
            log.flush()
            if behaviour(request) == "later":
                held.append(request)
                continue
            handle(request)
            for waiting in held:
                echo(waiting)
            held.clear()


if __name__ == "__main__":
    main()

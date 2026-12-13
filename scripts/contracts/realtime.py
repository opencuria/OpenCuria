"""Generate the typed realtime contract modules from ``contracts/realtime``.

The Socket.IO protocols (backend <-> runner, backend <-> web and mobile clients)
are defined once as JSON Schema in ``contracts/realtime/*.schema.json``. This
script writes each project's own typed module from them:

- backend: ``backend/common/generated/realtime_{runner,frontend}.py``
- runner: ``runner/src/generated/realtime_runner.py``
- clients: ``packages/chat-core/src/generated/realtimeFrontend.ts``

Python payload types come from datamodel-code-generator (pinned in the backend's
and runner's requirements-dev.txt), TypeScript types from json-schema-to-typescript
(pinned in the root package.json, run by ``realtime_types.mjs``). The event
catalogue (names, directions, acks) and the shared constants are rendered here.

Usage, with an interpreter that has a requirements-dev.txt installed::

    backend/.venv/bin/python scripts/contracts/realtime.py           # regenerate
    backend/.venv/bin/python scripts/contracts/realtime.py --check   # fail on drift

``--target backend|runner|typescript`` and ``--output <path>`` (repeatable) limit
the run.

Both modes also validate the examples in ``contracts/realtime/examples`` (real
payloads recorded with ``{placeholder}`` strings for paths and ids) against the
payload type of their event, for every schema whose Python module the run renders.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from pydantic import TypeAdapter, ValidationError

#: A parsed JSON Schema document (or part of it).
Json = dict[str, Any]

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = ROOT / "contracts" / "realtime"
EXAMPLES = SCHEMAS / "examples"
#: A ``{name}`` placeholder inside an example's strings.
PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")
COMMAND = "python scripts/contracts/realtime.py"

#: Catalogue directions: root property of a schema -> generated event class.
DIRECTIONS = {
    "runner_to_backend": (
        "RunnerToBackendEvent",
        "An event the runner emits and the backend handles.",
    ),
    "runner_to_backend_calls": (
        "RunnerToBackendCall",
        "An event the runner sends with an ack callback the backend answers.",
    ),
    "backend_to_runner": (
        "BackendToRunnerEvent",
        "An event the backend emits and the runner handles.",
    ),
    "backend_to_runner_calls": (
        "BackendToRunnerCall",
        "An event the backend sends with sio.call; the runner's handler answers.",
    ),
    "server_events": (
        "ServerEvent",
        "An event the backend emits to /frontend clients.",
    ),
    "client_events": (
        "ClientEvent",
        "An event a /frontend client emits and the backend handles.",
    ),
}


@dataclass(frozen=True)
class Output:
    """One generated file: its schema, path and Python target version."""

    schema: str
    path: str
    python: str = ""


TARGETS: dict[str, tuple[Output, ...]] = {
    "backend": (
        Output("", "backend/common/generated/__init__.py"),
        Output("runner", "backend/common/generated/realtime_runner.py", "3.11"),
        Output("frontend", "backend/common/generated/realtime_frontend.py", "3.11"),
    ),
    "runner": (
        Output("", "runner/src/generated/__init__.py"),
        Output("runner", "runner/src/generated/realtime_runner.py", "3.10"),
    ),
    "typescript": (
        Output("frontend", "packages/chat-core/src/generated/realtimeFrontend.ts"),
    ),
}

PACKAGE_INIT = '''"""Generated contract modules. Do not edit; see scripts/contracts/realtime.py."""
'''

CATALOGUE_PREAMBLE = """

# ---------------------------------------------------------------------------
# Event catalogue and constants (scripts/contracts/realtime.py)
# ---------------------------------------------------------------------------

P = TypeVar("P")
A = TypeVar("A")
"""

EVENT_CLASS = '''

class {name}(str, Generic[P]):
    """{doc}

    The value is the event name; ``payload`` is the payload type.
    """

    payload: Any

    def __new__(cls, name: str, payload: Any) -> Self:
        """Name an event and attach its payload type."""
        event = super().__new__(cls, name)
        event.payload = payload
        return event


class {name}Emitter(Protocol):
    """Sends a ``{name}`` with its payload, for example ``sio.emit``."""

    def __call__(self, event: {name}[P], payload: P, /) -> Awaitable[None]:
        """Send *payload* as *event*."""
        ...
'''

CALL_CLASS = '''

class {name}(str, Generic[P, A]):
    """{doc}

    The value is the event name; ``payload`` and ``ack`` are the payload types.
    """

    payload: Any
    ack: Any

    def __new__(cls, name: str, payload: Any, ack: Any) -> Self:
        """Name an event and attach its payload and ack types."""
        event = super().__new__(cls, name)
        event.payload = payload
        event.ack = ack
        return event
'''


#: Rendered beside the frame limit: both ends refuse oversized messages before
#: sending, because the receiver would close the whole connection.
FRAME_CHECK = '''

def check_frame_size(encoded: str | bytes | list[str | bytes]) -> None:
    """Raise ``ValueError`` if an encoded Socket.IO message exceeds one frame.

    Engine.IO prefixes text messages with a one-byte packet type.
    """
    frames = encoded if isinstance(encoded, list) else [encoded]
    for frame in frames:
        size = len(frame)
        if isinstance(frame, str) and 4 * size >= SOCKETIO_MAX_FRAME_BYTES:
            size = len(frame.encode())  # only large frames need exact bytes
        if size + 1 > SOCKETIO_MAX_FRAME_BYTES:
            raise ValueError(
                f"Socket.IO message of {size} bytes exceeds the "
                f"{SOCKETIO_MAX_FRAME_BYTES} byte frame limit"
            )
'''


def header(schema: str, comment: str) -> str:
    """Return the generated-file header for *schema*."""
    return (
        f"{comment} Generated from contracts/realtime/{schema}.schema.json by\n"
        f"{comment} scripts/contracts/realtime.py. Do not edit: change the schema and\n"
        f"{comment} run `{COMMAND}`.\n"
    )


def load(schema: str) -> Json:
    """Read one contract document."""
    document: Json = json.loads((SCHEMAS / f"{schema}.schema.json").read_text())
    return document


def run_program(argv: list[str]) -> str:
    """Run a generator program (no shell) and return its standard output."""
    result = subprocess.run(  # noqa: S603 -- argv of a generator program, no shell
        argv, check=True, capture_output=True, text=True
    )
    return result.stdout


def constant_name(event: str) -> str:
    """Return the Python constant naming *event* (``runner:heartbeat`` -> ...)."""
    return re.sub(r"[^A-Za-z0-9]+", "_", event).upper()


def payload_types(document: Json, schema: str, python: str) -> str:
    """Run datamodel-code-generator over the payload definitions."""
    definitions = {"$defs": document["$defs"]}
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / f"{schema}.json"
        target = Path(tmp) / f"{schema}.py"
        source.write_text(json.dumps(definitions))
        argv = [
            sys.executable,
            "-m",
            "datamodel_code_generator",
            "--input",
            str(source),
            "--input-file-type",
            "jsonschema",
            "--output-model-type",
            "typing.TypedDict",
            "--target-python-version",
            python,
            "--use-standard-collections",
            "--use-union-operator",
            "--enum-field-as-literal",
            "all",
            "--use-schema-description",
            "--use-field-description",
            "--disable-timestamp",
            "--formatters",
            "builtin",
            "--custom-file-header",
            header(schema, "#").rstrip("\n"),
            "--output",
            str(target),
        ]
        run_program(argv)
        body = target.read_text()
    # The definitions-only root has no type of its own.
    body = body.replace("Model: TypeAlias = Any\n\n\n", "", 1)
    body = add_imports(body, "typing", {"Final", "Generic", "Protocol", "TypeVar"})
    body = body.replace(
        "from __future__ import annotations\n\n",
        "from __future__ import annotations\n\nfrom collections.abc import Awaitable\n",
        1,
    )
    return add_imports(body, "typing_extensions", {"Self"})


def add_imports(body: str, module: str, names: set[str]) -> str:
    """Add *names* to the ``from module import ...`` line of generated code."""
    prefix = f"from {module} import "
    lines = body.split("\n")
    for index, line in enumerate(lines):
        if line.startswith(prefix):
            current = {name.strip() for name in line[len(prefix) :].split(",")}
            lines[index] = prefix + ", ".join(sorted(current | names))
            return "\n".join(lines)
    raise SystemExit(f"generated code has no `{prefix}...` line")


def ref_name(schema: Json) -> str:
    """Return the definition name a ``$ref`` schema points to."""
    reference: str = schema["$ref"]
    return reference.rsplit("/", 1)[1]


def direction_lines(direction: str, entries: Json, seen: set[str]) -> list[str]:
    """Render one direction: its event class, event constants and their tuple."""
    cls, doc = DIRECTIONS[direction]
    call = direction.endswith("_calls")
    lines = [(CALL_CLASS if call else EVENT_CLASS).format(name=cls, doc=doc), "\n\n"]
    names: list[str] = []
    events: Json = entries["properties"]
    for event, schema in events.items():
        name = constant_name(event)
        if name in seen:
            raise SystemExit(f"duplicate event constant {name} ({event})")
        seen.add(name)
        names.append(name)
        if call:
            payload = ref_name(schema["properties"]["payload"])
            ack = ref_name(schema["properties"]["ack"])
            lines.append(
                f"{name}: Final = {cls}[{payload}, {ack}](\n"
                f'    "{event}", {payload}, {ack}\n)\n'
            )
        else:
            payload = ref_name(schema)
            lines.append(f'{name}: Final = {cls}[{payload}]("{event}", {payload})\n')
    members = "".join(f"\n    {name}," for name in names)
    lines.append(
        f"\n#: {entries['description']}\n{direction.upper()}: Final = ({members}\n)\n"
    )
    return lines


def name_sets(value: object) -> dict[str, list[str]] | None:
    """Return a constant that maps names to sets of names (JSON string arrays)."""
    if not isinstance(value, dict):
        return None
    sets: dict[str, list[str]] = {}
    for key, names in cast("dict[object, object]", value).items():
        if not isinstance(key, str) or not isinstance(names, list):
            return None
        items = cast("list[object]", names)
        if not all(isinstance(item, str) for item in items):
            return None
        sets[key] = [str(item) for item in items]
    return sets


def constant_definition(name: str, value: object) -> str:
    """Render one contract constant; name-set maps become read-only frozensets."""
    sets = name_sets(value)
    if sets is None:
        return f"{name}: Final = {value!r}\n"
    entries = "".join(
        f"\n        {json.dumps(key)}: frozenset({{{', '.join(map(json.dumps, names))}}}),"
        if names
        else f"\n        {json.dumps(key)}: frozenset(),"
        for key, names in sets.items()
    )
    return (
        f"{name}: Final[Mapping[str, frozenset[str]]] = MappingProxyType(\n"
        f"    {{{entries}\n    }}\n)\n"
    )


def name_set_imports(body: str, document: Json) -> str:
    """Add the imports name-set constants need to a generated module."""
    constants: Json = document.get("x-constants", {})
    if not any(name_sets(item["value"]) is not None for item in constants.values()):
        return body
    body = add_imports(body, "collections.abc", {"Mapping"})
    return body.replace(
        "\nfrom typing import ",
        "\nfrom types import MappingProxyType\nfrom typing import ",
        1,
    )


def catalogue(document: Json) -> str:
    """Render the event classes, event constants and shared constants."""
    lines = [CATALOGUE_PREAMBLE]
    seen: set[str] = set()
    directions: Json = document["properties"]
    for direction, entries in directions.items():
        lines.extend(direction_lines(direction, entries, seen))
    constants: Json = document.get("x-constants", {})
    for name, constant in constants.items():
        if name in seen:
            raise SystemExit(f"constant {name} collides with an event constant")
        lines.append(f"\n#: {constant['description']}\n")
        lines.append(constant_definition(name, constant["value"]))
    if "SOCKETIO_MAX_FRAME_BYTES" in constants:
        lines.append(FRAME_CHECK)
    return "".join(lines)


def render_python(output: Output) -> str:
    """Return the content of one generated Python file."""
    if not output.schema:
        return PACKAGE_INIT
    document = load(output.schema)
    body = payload_types(document, output.schema, output.python)
    return name_set_imports(body, document) + catalogue(document)


def render_typescript() -> str:
    """Return the content of the generated TypeScript module (Node.js)."""
    script = Path(__file__).with_name("realtime_types.mjs")
    node = shutil.which("node")
    if node is None:
        message = "node is required to render the TypeScript module"
        raise RuntimeError(message)
    return run_program([node, str(script), "--stdout"])


def render(output: Output) -> str:
    """Return the expected content of *output*."""
    if output.path.endswith(".ts"):
        return render_typescript()
    return render_python(output)


def payload_definition(document: Json, event: str) -> str | None:
    """Return the name of *event*'s payload definition, or None if undeclared."""
    directions: Json = document["properties"]
    for entries in directions.values():
        schema: Json | None = entries["properties"].get(event)
        if schema is not None:
            return ref_name(
                schema if "$ref" in schema else schema["properties"]["payload"]
            )
    return None


def import_rendered(code: str, name: str) -> ModuleType:
    """Import a rendered module so pydantic can resolve its payload types."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{name}.py"
        path.write_text(code)
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise SystemExit(f"cannot import the rendered module {name}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return module


def placeholders(value: object) -> set[str]:
    """Return the placeholder names used in the strings of a JSON *value*."""
    if isinstance(value, str):
        return set(PLACEHOLDER.findall(value))
    if isinstance(value, dict):
        return placeholders(list(cast("dict[object, object]", value).values()))
    if isinstance(value, list):
        items = cast("list[object]", value)
        return set[str]().union(*(placeholders(item) for item in items))
    return set()


def substitute(value: object, values: dict[str, str]) -> object:
    """Return a JSON *value* with every declared placeholder replaced."""
    if isinstance(value, str):
        return PLACEHOLDER.sub(lambda found: values[found.group(1)], value)
    if isinstance(value, list):
        return [substitute(item, values) for item in cast("list[object]", value)]
    if isinstance(value, dict):
        mapping = cast("dict[object, object]", value)
        return {key: substitute(item, values) for key, item in mapping.items()}
    return value


def example_problems(path: Path, modules: dict[str, ModuleType]) -> list[str]:
    """Check one example against the rendered payload type of its event."""
    example: Json = json.loads(path.read_text())
    module = modules.get(example["schema"])
    if module is None:
        return []
    name = path.relative_to(ROOT)
    definition = payload_definition(load(example["schema"]), example["event"])
    if definition is None:
        return [f"{name}: {example['event']} is not an event of {example['schema']}"]
    declared: dict[str, Json] = example["placeholders"]
    used = placeholders(example["payload"])
    problems = [
        f"{name}: undeclared placeholder {{{p}}}" for p in sorted(used - set(declared))
    ]
    problems += [
        f"{name}: unused placeholder {p}" for p in sorted(set(declared) - used)
    ]
    if problems:
        return problems
    samples = {key: str(spec["sample"]) for key, spec in declared.items()}
    try:
        TypeAdapter(getattr(module, definition)).validate_python(
            substitute(example["payload"], samples), strict=True
        )
    except ValidationError as exc:
        fields = sorted({".".join(map(str, error["loc"])) for error in exc.errors()})
        return [f"{name}: payload is not a {definition}: " + ", ".join(fields)]
    return []


def check_examples(rendered: dict[str, str]) -> list[str]:
    """Validate the examples of every schema rendered in this run."""
    modules = {
        schema: import_rendered(code, f"rendered_realtime_{schema}")
        for schema, code in rendered.items()
    }
    return [
        problem
        for path in sorted(EXAMPLES.glob("*.json"))
        for problem in example_problems(path, modules)
    ]


def main(argv: list[str] | None = None) -> int:
    """Regenerate (or with --check compare) the selected targets."""
    parser = argparse.ArgumentParser(description="Generate realtime contract code.")
    parser.add_argument("--check", action="store_true", help="fail on drift")
    parser.add_argument("--target", action="append", choices=sorted(TARGETS))
    parser.add_argument("--output", action="append", help="only this file (path)")
    args = parser.parse_args(argv)
    drift: list[str] = []
    targets: list[str] = args.target or sorted(TARGETS)
    selected: list[str] | None = args.output
    rendered: dict[str, str] = {}
    for target in targets:
        for output in TARGETS[target]:
            if selected and output.path not in selected:
                continue
            path = ROOT / output.path
            content = render(output)
            if output.python:
                rendered.setdefault(output.schema, content)
            current = path.read_text() if path.exists() else None
            if current == content:
                continue
            if args.check:
                drift.append(output.path)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            sys.stdout.write(f"wrote {output.path}\n")
    if drift:
        sys.stderr.write(
            "Generated realtime contract code is out of date: "
            + ", ".join(drift)
            + f"\nRegenerate with `{COMMAND}`.\n"
        )
    problems = check_examples(rendered)
    for problem in problems:
        sys.stderr.write(f"Realtime contract example: {problem}\n")
    return 1 if drift or problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

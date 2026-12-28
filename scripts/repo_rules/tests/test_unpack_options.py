from repo_rules.unpack_options import THIRD_PARTY, ThirdParty, option_problems

OPTIONS = """\
from typing import NotRequired, Required, TypedDict


class Base(TypedDict, total=False):
    #: The run's tools (required).
    tools: Required[list[str]]
    #: Sink of events; absent: None.
    emit: object


class RunOptions(Base, total=False):
    #: Effort; absent: "high".
    effort: str
    timeout: float
    #: Retries of the run.
    retries: int


class Fields(TypedDict):
    #: Title of the row (required).
    title: str
    #: Owner; absent: None.
    owner: NotRequired[int | None]
"""
SERVICE = """\
from typing import Unpack

from apps.runs.options import Fields
from .options import RunOptions


def create(**fields: Unpack[Fields]) -> None:
    del fields


class Service:
    async def run(self, **options: Unpack[RunOptions]) -> None:
        del options
"""
PATH = "backend/apps/runs/service.py"
OPTIONS_PATH = "backend/apps/runs/options.py"


def _problems(texts, third_party=()):
    return option_problems(texts, third_party)


def test_every_key_needs_a_doc_and_optional_keys_their_default():
    problems = _problems({PATH: SERVICE, OPTIONS_PATH: OPTIONS})

    assert problems == [
        f"{OPTIONS_PATH}:14 RunOptions.timeout: document the key in a #: comment",
        (
            f"{OPTIONS_PATH}:16 RunOptions.retries: name the default of the "
            "optional key (absent: ...)"
        ),
    ]


def test_a_documented_options_type_passes():
    fixed = OPTIONS.replace(
        "    timeout: float\n", "    #: Seconds; absent: 30.\n    timeout: float\n"
    ).replace("#: Retries of the run.", "#: Retries of the run; absent: 0.")

    assert _problems({PATH: SERVICE, OPTIONS_PATH: fixed}) == []


def test_an_options_type_outside_the_project_fails_unless_listed():
    module = (
        "import socketio\n\n"
        "async def connect(**options: Unpack[socketio.ConnectOptions]) -> None:\n"
        "    del options\n"
    )
    path = "runner/src/interfaces/websocket/connection.py"
    listed = (ThirdParty(path, "socketio.ConnectOptions", "library override"),)

    assert _problems({path: module}) == [
        (
            f"{path}:3: Unpack[socketio.ConnectOptions] is not a module-level "
            "TypedDict of the project"
        )
    ]
    assert _problems({path: module}, listed) == []


def test_stale_and_unreasoned_third_party_entries_fail():
    listed = (ThirdParty("runner/src/gone.py", "lib.Options", " "),)

    assert _problems({}, listed) == [
        "THIRD_PARTY entry runner/src/gone.py lib.Options is unused",
        "THIRD_PARTY entry runner/src/gone.py lib.Options has no reason",
    ]


def test_tests_migrations_and_other_trees_are_not_checked():
    undocumented = SERVICE + "\n\n" + OPTIONS.replace("#:", "#")

    assert _problems({"backend/tests/apps/test_x.py": undocumented}) == []
    assert _problems({"backend/apps/runs/migrations/0001.py": undocumented}) == []
    assert _problems({"scripts/x.py": undocumented}) == []


def test_runner_and_push_proxy_modules_resolve_their_imports():
    runner = SERVICE.replace("apps.runs.options", "src.runs.options")
    problems = _problems(
        {
            "runner/src/runs/service.py": runner,
            "runner/src/runs/options.py": OPTIONS,
        }
    )

    assert len(problems) == 2
    assert all(
        problem.startswith("runner/src/runs/options.py:") for problem in problems
    )


def test_a_base_outside_the_project_is_reported():
    module = (
        "from lib import Base\n\n"
        "class Options(Base, total=False):\n"
        "    #: Effort; absent: low.\n"
        "    effort: str\n\n"
        "def run(**options: Unpack[Options]) -> None:\n"
        "    del options\n"
    )

    assert _problems({PATH: module}) == [f"{PATH}: Options extends Base, not found"]


def test_the_shipped_entries_carry_reasons():
    assert all(entry.reason.strip() for entry in THIRD_PARTY)


DOCUMENTED = """\
from typing import TypedDict


class Fields(TypedDict):
    #: Title of the row (required).
    title: str
"""
INTERFACES = """\
from abc import ABC, ABCMeta
from typing import Protocol, Unpack

from .options import Fields


class Port(Protocol):
    def start(self, **fields: Unpack[Fields]) -> None: ...


class Store(ABC):
    def save(self, **fields: Unpack[Fields]) -> None:
        del fields


class Meta(metaclass=ABCMeta):
    def put(self, **fields: Unpack[Fields]) -> None:
        del fields


class Local:
    def __init__(self, **fields: Unpack[Fields]) -> None:
        del fields

    def run(self, **fields: Unpack[Fields]) -> None:
        del fields

    def local_only(self, **fields: Unpack[Fields]) -> None:
        del fields


class Remote:
    def run(self, **fields: Unpack[Fields]) -> None:
        del fields


class Single:
    def run(self, **fields: Unpack[Fields]) -> None:
        del fields


Facade = Local | Remote
Maybe = Single | None
"""


def test_interface_methods_take_no_unpacked_options():
    texts = {OPTIONS_PATH: DOCUMENTED, PATH: INTERFACES}

    advice = "it takes one frozen dataclass, not **options: Unpack[...] (SPEC 2)"
    assert _problems(texts) == [
        f"{PATH}:8: Port.start is an interface method; {advice}",
        f"{PATH}:12: Store.save is an interface method; {advice}",
        f"{PATH}:17: Meta.put is an interface method; {advice}",
        f"{PATH}:25: Local.run is an interface method; {advice}",
        f"{PATH}:33: Remote.run is an interface method; {advice}",
    ]

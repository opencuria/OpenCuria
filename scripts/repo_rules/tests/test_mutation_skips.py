import ast
import textwrap
from collections.abc import Mapping

import pytest

from repo_rules.mutation_skips import functions, module_problems, problems

MODULE = "pkg/mod.py"


def check(source: str, codes: Mapping[str, object] | None = None) -> list[str]:
    return module_problems(MODULE, textwrap.dedent(source), codes)


def test_functions_mutmut_mutates_raise_no_problem():
    assert (
        check(
            """\
        class Limit:
            @staticmethod
            def low(value):
                return min(value, 1)

            @classmethod
            def high(cls, value):
                return max(value, 2)

            def clamp(self, value):
                return value + 1


        def helper(value):
            return value * 2
        """
        )
        == []
    )


@pytest.mark.parametrize(
    ("decorators", "shown"),
    [
        (["functools.lru_cache(maxsize=1)"], "@functools.lru_cache(...)"),
        (["app.route"], "@app.route"),
        (["staticmethod", "override"], "@staticmethod, @override"),
        (["builtins.staticmethod"], "@builtins.staticmethod"),
        (["override", "app.route"], "@override, @app.route"),
    ],
)
def test_a_decorated_function_mutmut_leaves_out_fails(decorators, shown):
    lines = "".join(f"    @{decorator}\n" for decorator in decorators)
    source = f"class Limit:\n{lines}    def low(self, value):\n        return value\n"

    assert check(source) == [
        (
            f"{MODULE}:{2 + len(decorators)} Limit.low: mutmut never mutates it "
            f"(decorated with {shown})"
        )
    ]


def test_a_decorated_function_without_logic_needs_no_mutants():
    assert (
        check(
            """\
        import abc


        class Port(abc.ABC):
            @abc.abstractmethod
            def send(self, value):
                \"\"\"Send *value*.\"\"\"

            @typing.overload
            def get(self, key: int) -> int: ...

            @app.route
            def nothing(self):
                pass
        """
        )
        == []
    )


TRANSPARENT = """\
import contextlib
import functools

from typing_extensions import override


class Backend(Base):
    @override
    def connect(self, host):
        return self.dial(host, 443)

    @property
    def ready(self):
        return self.count > 0

    @override
    def name(self):
        return self._name


@functools.cache
def backend():
    return Backend(timeout=5)


@contextlib.contextmanager
def opened(path):
    handle = open(path, "rb")
    yield handle
"""


def test_transparent_decorators_need_a_mutant_of_their_mutable_functions():
    assert check(TRANSPARENT, {}) == [
        f"{MODULE}:{line} {name}: decorated, and the run has no mutant of it: "
        "run mutmut through repo_rules.mutmut_launcher"
        for line, name in [
            (9, "Backend.connect"),
            (13, "Backend.ready"),
            (22, "backend"),
            (27, "opened"),
        ]
    ]


def test_a_launcher_run_mutates_the_transparent_decorated_functions():
    codes = {
        "pkg.mod.xǁBackendǁconnect__mutmut_1": 1,
        "pkg.mod.xǁBackendǁready__mutmut_3": 1,
        "pkg.mod.x_backend__mutmut_1": 1,
        "pkg.mod.x_opened__mutmut_2": 0,
    }

    assert check(TRANSPARENT, codes) == []


def test_only_calls_mutmut_mutates_make_a_function_mutable():
    source = """\
    @override
    def size(self, value):
        return len(value) if isinstance(value, list) else len(str(value))


    @override
    def count(self, value):
        return len(value)


    @override
    def checked(self, value):
        return isinstance(value, int)
    """

    assert check(source, {}) == [
        (
            f"{MODULE}:2 size: decorated, and the run has no mutant of it: "
            "run mutmut through repo_rules.mutmut_launcher"
        )
    ]


def test_annotations_and_docstrings_are_not_mutable():
    source = '''\
    @property
    def limit(self) -> Literal["a", 1]:
        """Return "the" limit."""
        value: Annotated[int, 5] = self._limit
        return value
    '''

    assert check(source, {}) == []


def test_nested_functions_follow_the_function_they_are_in():
    source = """\
    def create_app(settings):
        @contextlib.asynccontextmanager
        async def lifespan(app):
            yield settings.limit + 1

        @app.on_event("startup")
        def started():
            return settings.limit - 1

        return lifespan
    """

    assert check(source, {}) == [
        (
            f"{MODULE}:7 create_app.started: mutmut never mutates it "
            "(decorated with @app.on_event(...))"
        )
    ]


@pytest.mark.parametrize(
    ("source", "line", "name", "reason"),
    [
        (
            "class Port(Protocol):\n    def send(self):\n        return 1 + 1\n",
            2,
            "Port.send",
            "a method of a Protocol class",
        ),
        (
            "class Port(typing.Protocol[T]):\n    def send(self):\n        return 2\n",
            2,
            "Port.send",
            "a method of a Protocol class",
        ),
        (
            "class Mode(enum.Enum):\n    def __init__(self, v):\n        self.v = v\n",
            2,
            "Mode.__init__",
            "named __init__",
        ),
        (
            "class Pin:\n    def __new__(cls):\n        return object.__new__(cls)\n",
            2,
            "Pin.__new__",
            "named __new__",
        ),
        (
            "class A:\n    class Meta:\n        def name(self):\n            return 'a'\n",
            3,
            "A.Meta.name",
            "not a method of a class at the top level of the module",
        ),
        (
            "if DEBUG:\n    def name():\n        return 'a'\n",
            2,
            "name",
            "not at the top level of the module or of a class there",
        ),
        (
            (
                "def f():\n    class Port(Protocol):\n        def send(self):\n"
                "            return 1\n    return Port\n"
            ),
            3,
            "f.Port.send",
            "a method of a Protocol class",
        ),
    ],
)
def test_code_mutmut_never_reaches_fails(source, line, name, reason):
    assert check(source) == [
        f"{MODULE}:{line} {name}: mutmut never mutates it ({reason})"
    ]


def test_an_enum_init_is_only_skipped_in_enums():
    assert (
        check("class Pin:\n    def __init__(self, v):\n        self.v = v + 1\n") == []
    )


def test_a_no_mutate_pragma_fails():
    source = "def f(value):\n    return value + 1  # pragma: no mutate\n"

    assert check(source) == [
        (
            f"{MODULE}:2: '# pragma: no mutate' hides code from mutation testing, "
            "document equivalent mutants instead"
        )
    ]


def test_functions_report_where_each_function_is():
    found = list(functions(ast.parse(textwrap.dedent(TRANSPARENT))))

    assert [(item.qualname, item.line, item.mangled) for item in found] == [
        ("Backend.connect", 9, "xǁBackendǁconnect"),
        ("Backend.ready", 13, "xǁBackendǁready"),
        ("Backend.name", 17, "xǁBackendǁname"),
        ("backend", 22, "x_backend"),
        ("opened", 27, "x_opened"),
    ]
    assert [item.mutable for item in found] == [True, True, False, True, True]


def test_problems_read_every_module_of_the_run(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(
        "@app.route\ndef f():\n    return 1\n", encoding="utf-8"
    )
    codes = {MODULE: {}, "pkg/gone.py": {"pkg.gone.x_f__mutmut_1": 1}}

    assert problems(tmp_path, codes) == [
        "pkg/gone.py: mutated in the run but not in the project",
        f"{MODULE}:2 f: mutmut never mutates it (decorated with @app.route)",
    ]

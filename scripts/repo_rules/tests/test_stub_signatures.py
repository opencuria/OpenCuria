import importlib.util
import textwrap
from collections.abc import Callable
from types import ModuleType

import pytest

from repo_rules.stub_signatures import module_problems, problems, stub_modules

LIBRARY = textwrap.dedent(
    """\
    LIMIT = 3

    def connect(url, *, timeout=10, retries=0):
        return url

    def configure(**options):
        return options

    class Client:
        def send(self, event, data=None, namespace=None, timeout=60):
            return event

        @classmethod
        def from_url(cls, url, decode=False):
            return cls()

        def close(self):
            return None
    """
)


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    """The test library: LIBRARY written to a file and imported."""
    path = tmp_path_factory.mktemp("library") / "lib.py"
    path.write_text(LIBRARY)
    spec = importlib.util.spec_from_file_location("lib", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def check(library: ModuleType) -> Callable[[str], list[str]]:
    def checked(stub: str) -> list[str]:
        return module_problems("lib", textwrap.dedent(stub), library)

    return checked


def test_a_stub_that_matches_its_library_passes(check):
    assert (
        check(
            """\
            from typing import TypedDict
            from typing_extensions import Unpack

            LIMIT: int

            class _Options(TypedDict, total=False):
                timeout: float
                retries: int

            class _Internal:
                def anything(self, x: int) -> None: ...

            def connect(url: str, **options: Unpack[_Options]) -> str: ...
            def configure(**options: object) -> dict[str, object]: ...

            class Client:
                def send(self, event: str, data: object = None) -> str: ...
                @classmethod
                def from_url(cls, url: str, /) -> "Client": ...
            """
        )
        == []
    )


def test_names_the_library_lacks_fail(check):
    assert check(
        """\
        MISSING: int
        def gone() -> None: ...
        class Client:
            def reopen(self) -> None: ...
        class Server: ...
        """
    ) == [
        "lib.MISSING does not exist in the library",
        "lib.gone does not exist in the library",
        "lib.Client.reopen does not exist in the library",
        "lib.Server does not exist in the library",
    ]


def test_parameters_out_of_place_unknown_or_too_optional_fail(check):
    assert check(
        """\
        def connect(url: str = "", *, verify: bool = True) -> str: ...
        class Client:
            def send(self, event: str, data: object = None, timeout: float = 60) -> str: ...
            def close(self, force: bool = False) -> None: ...
        """
    ) == [
        "lib.connect: parameter 'url' is required",
        "lib.connect: takes no keyword parameter 'verify'",
        "lib.Client.send: parameter 4 is 'namespace', the stub says 'timeout'",
        "lib.Client.close: takes no positional parameter 'force'",
    ]


def test_required_parameters_left_out_and_foreign_star_parameters_fail(check):
    assert check(
        """\
        def connect(*args: object, **kwargs: object) -> str: ...
        class Client:
            def send(self) -> str: ...
        """
    ) == [
        "lib.connect: leaves out the required parameter 'url'",
        "lib.connect: takes no *args",
        "lib.connect: takes no **kwargs",
        "lib.Client.send: leaves out the required parameter 'event'",
    ]


def test_a_typed_dict_option_the_library_lacks_fails(check):
    assert check(
        """\
        from typing import TypedDict
        from typing_extensions import Unpack

        class Options(TypedDict, total=False):
            timeout: float
            proxy: str

        def connect(url: str, **options: Unpack[Options]) -> str: ...
        """
    ) == ["lib.connect: takes no keyword parameter 'proxy'"]


def test_stub_files_name_their_modules(tmp_path):
    (tmp_path / "lib" / "sub").mkdir(parents=True)
    (tmp_path / "lib" / "__init__.pyi").write_text("LIMIT: int\n")
    (tmp_path / "lib" / "sub" / "client.pyi").write_text("")
    (tmp_path / "flat.pyi").write_text("")

    assert list(stub_modules(tmp_path)) == ["flat", "lib", "lib.sub.client"]


def test_every_stub_module_is_imported_and_checked(tmp_path, library):
    (tmp_path / "lib.pyi").write_text("LIMIT: int\nMISSING: int\n")
    (tmp_path / "absent.pyi").write_text("")

    def importer(name: str) -> ModuleType:
        if name == "absent":
            raise ModuleNotFoundError(name)
        return library

    assert problems(tmp_path, importer) == [
        "absent: the library is not importable (absent)",
        "lib.MISSING does not exist in the library",
    ]

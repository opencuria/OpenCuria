"""Test layout of the TypeScript workspaces: tests mirror the modules they test.

The workspaces are ``webapp``, ``mobile`` and every ``packages/<name>``.

Forward rule, every test file maps to an existing module and names it:

* webapp and mobile colocate: ``<Name>[.<aspect>].test.<ts|tsx|mjs>`` lies next
  to the module ``<Name>`` (``<Name>.ts|tsx|vue|mjs|js|cjs``; the platform
  variants ``<Name>.ios``/``<Name>.android`` are ``<Name>``, and a folder
  ``<Name>/`` with an ``index`` file is the module ``<Name>``);
* packages mirror ``src``: ``packages/<p>/test/<path>/<Name>[.<aspect>].test.*``
  tests ``packages/<p>/src/<path>/<Name>``; the Python driver tests
  ``packages/<p>/test/<path>/test_<module>[_<aspect>].py`` test
  ``packages/<p>/<path>/<module>.py`` (longest module name wins);
* Kotlin and Java unit tests mirror their package:
  ``<module>/src/test/<java|kotlin>/<package>/<Name>[<Aspect>]Test.kt`` tests
  ``<module>/src/main/<java|kotlin>/<package>/<Name>.kt`` and declares that
  package;
* a TypeScript test imports the module it is named after, directly or through
  a test helper it imports, or reads it as a file;
* tests of a property of a whole workspace (client boundaries, catalogue
  completeness, platform variant parity, contract drift) live in
  ``<workspace>/test/project/`` and nowhere else;
* shared test code uses the helper names of ``HELPERS``; nothing else lives in
  a ``test/`` folder.

Reverse rule, every module with logic has a test at the expected place: a
TypeScript, JavaScript or Vue module with a function, method or component that
has a non-trivial body (``script_logic``), a Python module with a function of
more than a declaration (``repository.python_body_has_logic``, shared with the
Python rule) or a script top level, and every Kotlin, Swift, native or shell
source. Out of scope are generated and vendored files
(``scope.py``), ``.d.ts`` declarations, modules without logic and the entries
of ``UNTESTED`` (config files, Expo routes that only render a screen,
native-only code, declarative modules), each with a reason. An entry that
excuses no file fails, and a declarative entry fails once a module it excuses
branches or loops (``script_logic.script_branches``): from then on the module
needs a test.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property

from repo_rules import scope
from repo_rules.kotlin import plain_kotlin
from repo_rules.repository import matches, python_body_has_logic
from repo_rules.script_logic import has_logic, script_branches

_WORKSPACE = re.compile(r"(webapp|mobile|packages/[^/]+)/")
_SCRIPT_TEST = re.compile(r"\.test\.(?:ts|tsx|mts|js|jsx|mjs|cjs)$")
_OTHER_TEST_NAMING = re.compile(r"\.spec\.(?:ts|tsx|mts|js|jsx|mjs|cjs)$")
_SCRIPT = re.compile(r"\.(?:ts|tsx|mts|cts|vue|js|jsx|mjs|cjs)$")
_PLATFORM = re.compile(r"\.(?:ios|android|native|web)$")
_JVM_TEST = re.compile(r"(.+)/src/test/(java|kotlin)/(.+)/([^/]+)\.(kt|java)$")
_PYTHON_TEST = re.compile(r"(packages/[^/]+)/test/(?:(.+)/)?test_([^/]+)\.py$")
_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)", re.MULTILINE)
_LITERAL = re.compile(r"""(['"`])([^'"`\n$]+)\1""")
_FILE_NAME = re.compile(r"[\w.-]+\.(?:ts|tsx|mts|cts|vue|js|jsx|mjs|cjs)")
_CODE = re.compile(
    r"\.(?:ts|tsx|mts|cts|vue|js|jsx|mjs|cjs|py|kt|java|swift|m|mm|c|cpp|h|sh)$"
)

PROJECT_TESTS = "test/project/"

# Module specifiers the workspaces resolve by configuration (tsconfig paths,
# Vite aliases, package exports) and build outputs tests run instead of src.
ALIASES: Mapping[str, str] = {
    "@/": "webapp/src/",
    "@opencuria/chat-core/": "packages/chat-core/src/",
    "@opencuria/client/": "packages/client/src/",
    # esbuild bundles src/server.ts and src/worker.ts to dist/ (build.mjs).
    "packages/computer-use/dist/": "packages/computer-use/src/",
}


@dataclass(frozen=True)
class Entry:
    """A glob of tracked files with the reason the rule treats them specially."""

    pattern: str
    reason: str
    kind: str = "helper"


HELPERS: tuple[Entry, ...] = (
    Entry(
        "**/*.fixtures.ts*", "Builders, fakes and mounts shared by tests (.ts, .tsx)."
    ),
    Entry("**/testUtils.*", "Render and client helpers shared by a folder's tests."),
    Entry("**/test-mocks/**", "Stand-ins for native modules, aliased by Vitest."),
    Entry("*/test/setup.*", "Global setup the test runner loads before every file."),
    Entry("mobile/test/native-ui/*.cjs", "Jest stand-ins for native UI (setup.cjs)."),
    Entry("packages/*/test/**/*_fixtures.py", "Fakes shared by the Python tests."),
    Entry(
        "packages/computer-use/test/fixtures/**",
        "Sample GTK and Qt apps and web pages the end-to-end tests drive.",
    ),
)

KINDS = frozenset({"config", "route", "native", "declarative"})

UNTESTED: tuple[Entry, ...] = (
    Entry("*/eslint.config.ts", "ESLint configuration of the workspace.", "config"),
    Entry("mobile/babel.config.cjs", "Babel configuration of the Expo app.", "config"),
    Entry(
        "packages/computer-use/build.mjs",
        "esbuild configuration of the runtime bundle (its vite.config); "
        "server.runtime.test.mjs checks the shipped artifact against the build.",
        "config",
    ),
    Entry(
        "packages/computer-use/pack.py",
        "Packs the built dist/ into the runner asset (the build step after build.mjs); "
        "server.runtime.test.mjs checks the shipped manifest against the build and "
        "the runner's test_computer_use_artifact.py the asset's hash and layout.",
        "config",
    ),
    Entry(
        "webapp/entrypoint.sh",
        "Container start script: writes the SPA's config.json from the environment.",
        "config",
    ),
    Entry(
        "mobile/app/*.tsx",
        "Expo Router routes that only render a screen of src/screens "
        "(dependency-cruiser: mobile-routes-render-screens).",
        "route",
    ),
    # Modules that only state values: a test could only restate them.
    Entry(
        "mobile/src/ui/outlinedField.android.ts",
        "The Android text field's design values (theme colors per state, a 12 dp "
        "rounded shape, selection colors); NativeTextField.android.test checks "
        "them on the rendered field.",
        "declarative",
    ),
    Entry(
        "mobile/src/ui/OpenCuriaMark.tsx",
        "The logo: six fixed facets in the theme's text and brand colors.",
        "declarative",
    ),
    # Native code of the Expo modules, per module. Plain classes that a JVM
    # unit test can run get one under android/src/test (the Android CI job
    # runs them); the rest needs the Android framework, a device or a macOS
    # runner, which CI does not have.
    Entry(
        "mobile/modules/opencuria-app-runtime/android/src/main/**",
        "The published-app runtime: activities, WebView, home-screen widget, "
        "recorder, menus and the sandboxed secure store and networking, all over "
        "Android framework classes (Context, WebView, AppWidget, MediaProjection); "
        "AppPathPolicy, the file sandbox's path rules, has JVM tests.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-highlights/android/src/main/**",
        "The JNI bridge of the C highlighter; tools/files/highlights.test covers "
        "the JavaScript side over the module's records.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-native-ui/android/src/main/**",
        "The native Android toolbar view; the Android Jest tests of ScreenToolbar and "
        "ModalFrame check the props it receives.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-pdf/android/src/main/**",
        "The page view over Android's PdfRenderer; tools/files/PdfPreview.test "
        "covers its JavaScript side.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-push/android/src/main/**",
        "The FCM service and the Android Keystore key store (the AndroidKeyStore "
        "provider exists only on a device) and the ongoing notification; its state "
        "and texts, WebPushDecryptor and RelayedMessage have JVM tests.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-terminal/android/src/main/**",
        "The libghostty JNI bridge and the Canvas and input views; "
        "TerminalOutputBuffer and TerminalFrame have JVM tests.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-app-runtime/ios/**",
        "The published-app runtime over UIKit, WKWebView and a second React "
        "Native host; CI has no macOS runner.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-highlights/ios/**",
        "The Swift module around the C highlighter; tools/files/highlights.test "
        "covers the JavaScript side.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-pdf/ios/**",
        "The PDFKit view; CI has no macOS runner.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-push/ios/**",
        "The push module and the CryptoKit decryption it shares with the "
        "notification service extension; CI has no macOS runner for XCTest "
        "(the Android decryptor's JVM test pins the RFC 8291 vectors).",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-terminal/ios/**",
        "The libghostty Metal view and UIKit input field; CI has no macOS runner.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-push/extension/**",
        "The iOS notification service extension and the Live Activity's SwiftUI "
        "views, run only on iOS.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-highlights/cpp/*.[ch]",
        "The C highlighter compiled into the native module for both platforms.",
        "native",
    ),
    Entry(
        "mobile/modules/opencuria-terminal/scripts/*.sh",
        "Builds the vendored libghostty with the Android and iOS toolchains.",
        "native",
    ),
)


@dataclass(frozen=True)
class Elsewhere:
    """A test that cannot lie next to its module, and the module it tests."""

    test: str
    module: str
    reason: str


ELSEWHERE: tuple[Elsewhere, ...] = (
    Elsewhere(
        "mobile/src/apps/app-inspector.test.ts",
        "mobile/modules/opencuria-app-runtime/inspector/app-inspector.js",
        "inspector/ is an Android asset directory: every file in it ships in the app.",
    ),
)


def workspace_of(path: str) -> str | None:
    """Return the workspace (``webapp``, ``mobile``, ``packages/<name>``) of a path."""
    match = _WORKSPACE.match(path)
    return match.group(1) if match else None


def _entry(path: str, entries: Iterable[Entry]) -> Entry | None:
    return next((entry for entry in entries if matches(path, entry.pattern)), None)


def is_helper(path: str) -> bool:
    """Return whether a path is shared test code with an allowed helper name."""
    return _entry(path, HELPERS) is not None


def is_test(path: str) -> bool:
    """Return whether a path is a test file of a workspace (any language)."""
    return bool(
        _SCRIPT_TEST.search(path)
        or _OTHER_TEST_NAMING.search(path)
        or _JVM_TEST.match(path)
        or _PYTHON_TEST.match(path)
    )


def module_keys(path: str) -> tuple[tuple[str, str], ...]:
    """Return the (folder, module name) keys of a source file.

    ``Foo.android.tsx`` is the module ``Foo``; ``foo/index.ts`` is both
    ``foo/index`` and the module ``foo`` of the parent folder.
    """
    folder, name = posixpath.split(path)
    stem = _PLATFORM.sub("", _CODE.sub("", name))
    keys = [(folder, stem)]
    if stem == "index":
        keys.append(posixpath.split(folder))
    return tuple(keys)


def _normalized(path: str) -> str:
    """Return a module path without suffix, platform variant and ``/index``."""
    path = _PLATFORM.sub("", _SCRIPT.sub("", path))
    return path.removesuffix("/index")


def _resolve(specifier: str, folder: str) -> str | None:
    for alias, target in ALIASES.items():
        if specifier.startswith(alias):
            return posixpath.normpath(target + specifier[len(alias) :])
    if specifier.startswith(("./", "../")):
        resolved = posixpath.normpath(posixpath.join(folder, specifier))
        for alias, target in ALIASES.items():
            if resolved.startswith(alias):
                return target + resolved[len(alias) :]
        return resolved
    return None


class Tree:
    """The tracked files of the workspaces and what the rule derives from them."""

    def __init__(
        self,
        texts: Mapping[str, str | None],
        elsewhere: tuple[Elsewhere, ...] = ELSEWHERE,
    ) -> None:
        """Index the tracked files (``texts`` maps each path to its text)."""
        self.texts = texts
        self.paths = sorted(path for path in texts if workspace_of(path) is not None)
        self.elsewhere = {entry.test: entry for entry in elsewhere}

    @cached_property
    def sources(self) -> list[str]:
        """Return the script modules a test may be named after."""
        return [
            path
            for path in self.paths
            if _SCRIPT.search(path)
            and not path.endswith(".d.ts")
            and not is_test(path)
            and not is_helper(path)
        ]

    @cached_property
    def modules(self) -> Mapping[str, Mapping[str, tuple[str, ...]]]:
        """Return folder -> module name -> the files of that module."""
        found: defaultdict[str, defaultdict[str, list[str]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for path in self.sources:
            for folder, name in module_keys(path):
                found[folder][name].append(path)
        return {
            folder: {name: tuple(files) for name, files in names.items()}
            for folder, names in found.items()
        }

    def references(self, path: str) -> set[str]:
        """Return the normalized module paths a file names in its literals."""
        text = self.texts.get(path) or ""
        folder = posixpath.dirname(path)
        found: set[str] = set()
        for match in _LITERAL.finditer(text):
            literal = match.group(2)
            resolved = _resolve(literal, folder)
            if resolved is not None:
                found.add(_normalized(resolved))
            elif _FILE_NAME.fullmatch(literal):
                # A file the test reads from its own folder (``path.join(__dirname,
                # "icons.tsx")``); a bare module name such as a describe title is
                # no reference.
                found.add(_normalized(posixpath.join(folder, literal)))
        return found

    def references_through_helpers(self, path: str) -> set[str]:
        """Return what a test names itself or through a helper or folder index.

        One step deep: a test may reach its module through a test helper it
        imports or through the ``index`` file of a folder (the shadcn-vue
        library folders export their components from ``index.ts``).
        """
        found = self.references(path)
        relays = [
            source
            for source in self.paths
            if _normalized(source) in found
            and (is_helper(source) or module_keys(source)[0][1] == "index")
        ]
        for relay in relays:
            found |= self.references(relay)
        return found


def _longest(name: str, candidates: Iterable[str], separator: str) -> str | None:
    fitting = [
        candidate
        for candidate in candidates
        if name == candidate or name.startswith(candidate + separator)
    ]
    return max(fitting, key=len, default=None)


@dataclass(frozen=True)
class Subject:
    """The module a test file is named after."""

    folder: str
    name: str

    @property
    def path(self) -> str:
        """Return the module path as ``references`` normalizes it."""
        return _normalized(f"{self.folder}/{self.name}")


def _script_test_folder(path: str, workspace: str) -> tuple[str | None, str | None]:
    """Return the folder whose module a test names, or why it lies wrongly."""
    relative = path[len(workspace) + 1 :]
    folder = posixpath.dirname(relative)
    if workspace.startswith("packages/"):
        if relative.startswith("test/"):
            mirrored = folder.removeprefix("test").lstrip("/")
            return posixpath.join(workspace, "src", mirrored).rstrip("/"), None
        return (
            None,
            f"tests of {workspace} live under {workspace}/test/, mirroring src/",
        )
    if relative.startswith("test/"):
        return None, (
            "tests live next to their module; tests of the whole workspace in "
            f"{workspace}/{PROJECT_TESTS}"
        )
    return posixpath.dirname(path), None


def script_test_problems(tree: Tree, path: str) -> list[str]:
    """Return why a TypeScript/JavaScript test file breaks the forward rule."""
    workspace = workspace_of(path) or ""
    if _OTHER_TEST_NAMING.search(path):
        return [f"{path}: name tests <Module>[.<aspect>].test.<ext>, not .spec"]
    if path[len(workspace) + 1 :].startswith(PROJECT_TESTS):
        return []
    folder, wrong_place = _script_test_folder(path, workspace)
    if folder is None and path not in tree.elsewhere:
        return [f"{path}: {wrong_place}"]
    subject = script_test_subject(tree, path)
    if subject is None:
        name = _SCRIPT_TEST.sub("", posixpath.basename(path))
        hint = "name a test <Module>[.<aspect>].test.<ext> after the module it tests"
        return [f"{path}: no module {name.split('.')[0]!r} in {folder}/; {hint}"]
    if subject.path not in tree.references_through_helpers(path):
        return [f"{path}: does not import {subject.path}, the module it is named after"]
    return []


def script_test_subject(tree: Tree, path: str) -> Subject | None:
    """Return the module a well-placed TypeScript/JavaScript test is named after."""
    if (elsewhere := tree.elsewhere.get(path)) is not None:
        if elsewhere.module not in tree.sources:
            return None
        return Subject(*module_keys(elsewhere.module)[0])
    workspace = workspace_of(path) or ""
    folder, _ = _script_test_folder(path, workspace)
    if folder is None or _OTHER_TEST_NAMING.search(path):
        return None
    name = _SCRIPT_TEST.sub("", posixpath.basename(path))
    module = _longest(name, tree.modules.get(folder, {}), ".")
    return None if module is None else Subject(folder, module)


def jvm_test_problems(tree: Tree, path: str, match: re.Match[str]) -> list[str]:
    """Return why a Kotlin/Java unit test (a ``_JVM_TEST`` match) breaks the rule."""
    root, language, package, name, _ = match.groups()
    problems: list[str] = []
    declared = _PACKAGE.search(tree.texts.get(path) or "")
    if declared is None or declared.group(1) != package.replace("/", "."):
        problems.append(f"{path}: declare package {package.replace('/', '.')}")
    if not name.endswith("Test"):
        return [*problems, f"{path}: name a unit test <Class>Test"]
    folder = f"{root}/src/main/{language}/{package}"
    classes = {
        posixpath.splitext(posixpath.basename(source))[0]
        for source in tree.paths
        if posixpath.dirname(source) == folder and source.endswith((".kt", ".java"))
    }
    if _longest_class(name.removesuffix("Test"), classes) is None:
        problems.append(f"{path}: no class {name.removesuffix('Test')} in {folder}/")
    return problems


def _longest_class(name: str, classes: Iterable[str]) -> str | None:
    fitting = [
        candidate
        for candidate in classes
        if name == candidate
        or (name.startswith(candidate) and name[len(candidate)].isupper())
    ]
    return max(fitting, key=len, default=None)


def python_test_problems(tree: Tree, path: str, match: re.Match[str]) -> list[str]:
    """Return why a Python test of a package (a ``_PYTHON_TEST`` match) breaks it."""
    package, folder, name = match.groups()
    source_folder = posixpath.join(package, folder or "")
    modules = {
        posixpath.basename(source).removesuffix(".py")
        for source in tree.paths
        if posixpath.dirname(source) == source_folder.rstrip("/")
        and source.endswith(".py")
        and not is_test(source)
    }
    if _longest(name, modules, "_") is None:
        return [f"{path}: no module {name}.py in {source_folder.rstrip('/')}/"]
    return []


def _in_test_folder(path: str) -> bool:
    workspace = workspace_of(path)
    return workspace is not None and path[len(workspace) + 1 :].startswith("test/")


def forward_problems(
    texts: Mapping[str, str | None], elsewhere: tuple[Elsewhere, ...] = ELSEWHERE
) -> list[str]:
    """Return every test file that maps to no module, and stray test code."""
    tree = Tree(texts, elsewhere)
    problems: list[str] = []
    for path in tree.paths:
        if _SCRIPT_TEST.search(path) or _OTHER_TEST_NAMING.search(path):
            problems.extend(script_test_problems(tree, path))
        elif jvm := _JVM_TEST.match(path):
            problems.extend(jvm_test_problems(tree, path, jvm))
        elif python := _PYTHON_TEST.match(path):
            problems.extend(python_test_problems(tree, path, python))
        elif _in_test_folder(path) and _CODE.search(path) and not is_helper(path):
            problems.append(
                f"{path}: test code in test/ is a test file or a named helper "
                "(*.fixtures.ts, testUtils.*, setup.*, *_fixtures.py)"
            )
    return problems


# --- Reverse rule ---------------------------------------------------------


@dataclass(frozen=True)
class MissingTest:
    """A module with logic that has no test file at the expected place."""

    path: str
    expected: str
    lines: int
    variants: tuple[str, ...] = ()

    @property
    def workspace(self) -> str:
        """Return the workspace of the module."""
        return workspace_of(self.path) or ""

    @property
    def area(self) -> str:
        """Return the folder that groups the module in reports (two levels deep)."""
        parts = posixpath.dirname(self.path).split("/")
        depth = len(self.workspace.split("/"))
        if parts[depth : depth + 1] == ["src"]:
            depth += 1
        return "/".join(parts[: depth + 2])

    def __str__(self) -> str:
        """Return the problem line for the module."""
        return f"{self.path}: logic without a test; expected {self.expected}"


_SCRIPT_STATEMENTS = (
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
)


def python_has_logic(source: str) -> bool:
    """Return whether a Python module has a function with a real body.

    A script whose top level loops, opens resources or handles errors has
    logic too (``pack.py``), like the build scripts of the TypeScript side.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return True
    return any(
        isinstance(statement, _SCRIPT_STATEMENTS) for statement in tree.body
    ) or any(
        python_body_has_logic(node.body)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


def module_has_logic(path: str, text: str) -> bool:
    """Return whether a source file holds logic a test should cover."""
    if _SCRIPT.search(path):
        return has_logic(path, text)
    if path.endswith(".py"):
        return python_has_logic(text)
    return True


def _candidate(path: str) -> bool:
    """Return whether the reverse rule judges a file before looking at its text."""
    return bool(
        _CODE.search(path)
        and not path.endswith(".d.ts")
        and not is_test(path)
        and not is_helper(path)
        and not _in_test_folder(path)
        and scope.in_scope(path)
    )


def _excused(path: str, text: str, entry: Entry | None) -> bool:
    return entry is not None and not (
        entry.kind == "native" and plain_kotlin(path, text)
    )


def needs_test(
    path: str, text: str | None, untested: tuple[Entry, ...] = UNTESTED
) -> bool:
    """Return whether a file is a source with logic no ``untested`` entry excuses."""
    return (
        text is not None
        and _candidate(path)
        and not _excused(path, text, _entry(path, untested))
        and module_has_logic(path, text)
    )


def expected_test(path: str) -> str:
    """Return where the reverse rule expects a module's test file."""
    workspace = workspace_of(path) or ""
    folder, name = module_keys(path)[0]
    if path.endswith(".py"):
        relative = posixpath.relpath(folder, workspace)
        return f"{workspace}/test/{relative}/test_{name}[_<aspect>].py"
    if jvm := re.match(r"(.+)/src/main/(java|kotlin)/(.+)$", folder):
        return f"{jvm.group(1)}/src/test/{jvm.group(2)}/{jvm.group(3)}/{name}Test.kt"
    if workspace.startswith("packages/") and folder.startswith(f"{workspace}/src"):
        mirrored = folder.replace(f"{workspace}/src", f"{workspace}/test", 1)
        return f"{mirrored}/{name}[.<aspect>].test.ts"
    return f"{folder}/{name}[.<aspect>].test.ts(x)"


class Coverage:
    """Which modules the test files of the tree are named after."""

    def __init__(self, tree: Tree) -> None:
        """Collect the subjects of every test file of *tree*."""
        self.tree = tree
        self.subjects: set[tuple[str, str]] = set()
        for path in tree.paths:
            self._add(path)

    def _add(self, path: str) -> None:
        if _SCRIPT_TEST.search(path):
            subject = script_test_subject(self.tree, path)
            if subject is not None:
                self.subjects.add((subject.folder, subject.name))
        elif match := _JVM_TEST.match(path):
            root, language, package, name, _ = match.groups()
            folder = f"{root}/src/main/{language}/{package}"
            classes = {
                key[1]
                for source in self.tree.paths
                if source.endswith((".kt", ".java"))
                for key in module_keys(source)
                if key[0] == folder
            }
            # <Class><Aspect>Test covers <Class>, as the forward rule maps it.
            subject = _longest_class(name.removesuffix("Test"), classes)
            self.subjects.add((folder, subject or name.removesuffix("Test")))
        elif match := _PYTHON_TEST.match(path):
            package, folder, name = match.groups()
            self.subjects.add((posixpath.join(package, folder or ""), name))

    def covers(self, path: str) -> bool:
        """Return whether a test is named after the module of a file."""
        if path.endswith(".py"):
            return self._covers_python(path)
        return any(key in self.subjects for key in module_keys(path))

    def _covers_python(self, path: str) -> bool:
        folder, name = module_keys(path)[0]
        workspace = workspace_of(path) or ""
        relative = posixpath.relpath(folder, workspace)
        test_folder = workspace if relative == "." else f"{workspace}/{relative}"
        return any(
            subject_folder.rstrip("/") == test_folder
            and (subject == name or subject.startswith(name + "_"))
            for subject_folder, subject in self.subjects
        )


def _lines(text: str) -> int:
    return text.count("\n") + (0 if text.endswith("\n") else 1) if text else 0


def missing_tests(
    texts: Mapping[str, str | None],
    untested: tuple[Entry, ...] = UNTESTED,
    elsewhere: tuple[Elsewhere, ...] = ELSEWHERE,
) -> list[MissingTest]:
    """Return the modules with logic that have no test file at the expected place."""
    tree = Tree(texts, elsewhere)
    coverage = Coverage(tree)
    uncovered: defaultdict[tuple[str, str], list[str]] = defaultdict(list)
    for path in tree.paths:
        text = texts.get(path)
        # The name lookup first: judging a module's text is the costly part.
        if not _candidate(path) or coverage.covers(path):
            continue
        if needs_test(path, text, untested):
            uncovered[module_keys(path)[0]].append(path)
    return [_missing(texts, files) for files in uncovered.values()]


def _missing(texts: Mapping[str, str | None], files: list[str]) -> MissingTest:
    primary = min(
        files, key=lambda path: (bool(_PLATFORM.search(_SCRIPT.sub("", path))), path)
    )
    variants = tuple(path for path in files if path != primary)
    return MissingTest(
        primary, expected_test(primary), _lines(texts[primary] or ""), variants
    )


def entry_problems(
    texts: Mapping[str, str | None],
    helpers: tuple[Entry, ...] = HELPERS,
    untested: tuple[Entry, ...] = UNTESTED,
    elsewhere: tuple[Elsewhere, ...] = ELSEWHERE,
) -> list[str]:
    """Return list entries that are invalid, stale or excuse no file."""
    tree = Tree(texts, elsewhere)
    problems = [
        f"{entry.pattern}: stale helper entry, it matches no tracked file"
        for entry in helpers
        if not any(matches(path, entry.pattern) for path in tree.paths)
    ]
    for moved in elsewhere:
        problems.extend(_elsewhere_problems(tree, moved))
    coverage = Coverage(tree)
    for entry in untested:
        problems.extend(_untested_problems(tree, coverage, entry))
    return problems


def _elsewhere_problems(tree: Tree, entry: Elsewhere) -> list[str]:
    problems: list[str] = []
    if not entry.reason.strip():
        problems.append(f"{entry.test}: a test placed elsewhere needs a reason")
    if entry.test not in tree.paths:
        problems.append(f"{entry.test}: stale elsewhere entry, no such test file")
    if entry.module not in tree.sources:
        problems.append(f"{entry.test}: its module {entry.module} does not exist")
    return problems


def _untested_problems(tree: Tree, coverage: Coverage, entry: Entry) -> list[str]:
    problems: list[str] = []
    if entry.kind not in KINDS:
        problems.append(
            f"{entry.pattern}: unknown kind {entry.kind!r}; allowed are "
            f"{', '.join(sorted(KINDS))}"
        )
    if not entry.reason.strip():
        problems.append(f"{entry.pattern}: an untested entry needs a reason")
    excused = [
        path
        for path in tree.paths
        if matches(path, entry.pattern)
        and _candidate(path)
        and not coverage.covers(path)
        and _excused(path, tree.texts.get(path) or "", entry)
        and module_has_logic(path, tree.texts.get(path) or "")
    ]
    if not excused:
        problems.append(
            f"{entry.pattern}: stale untested entry, every file it matches has a test "
            "or no logic"
        )
    if entry.kind == "declarative":
        problems.extend(
            f"{path}: a declarative entry excuses a module that branches or loops; "
            "it needs a test"
            for path in excused
            if script_branches(tree.texts.get(path) or "")
        )
    return problems

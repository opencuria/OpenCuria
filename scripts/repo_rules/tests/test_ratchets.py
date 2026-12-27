import json

import pytest

from repo_rules.ratchets import (
    Change,
    Tree,
    allowlist_problems,
    budget_problems,
    dependency_rule_problems,
    equivalent_problems,
    floor_problems,
    import_contract_problems,
    missing_allowlists,
    problems_of,
    pyprojects,
    pyright_problems,
    relax_reasons,
    ruff_problems,
    stryker_problems,
    tsconfig_problems,
)


def tree(files: dict[str, str]) -> Tree:
    return Tree(files.get, frozenset(files))


def change(
    before: dict[str, str], after: dict[str, str], changed: tuple[str, ...] = ()
) -> Change:
    return Change(tree(before), tree(after), frozenset(changed))


def as_json(data: object) -> str:
    return json.dumps(data)


BUDGET = "scripts/repo_rules/budgets/backend.json"


def test_budgets_may_only_shrink():
    pair = change(
        {BUDGET: as_json({"noqa": 3, "pragma-no-cover": 2})},
        {BUDGET: as_json({"noqa": 4, "pyright-ignore": 1})},
    )

    assert budget_problems(pair, ["backend.json"]) == [
        f"{BUDGET}: noqa 3 -> 4 (a budget may only shrink)",
        f"{BUDGET}: pyright-ignore 0 -> 1 (a budget may only shrink)",
    ]
    shrunk = change({BUDGET: as_json({"noqa": 3})}, {BUDGET: as_json({"noqa": 2})})
    assert budget_problems(shrunk, ["backend.json"]) == []


def test_a_new_gate_file_starts_its_ratchet():
    pair = change({}, {BUDGET: as_json({"noqa": 30})})

    assert budget_problems(pair, ["backend.json"]) == []


COVERAGE = "scripts/repo_rules/coverage/backend.json"


def test_floors_may_only_rise_and_a_group_goes_only_with_its_source():
    floors = {"total": 90, "apps/a": 95, "apps/b": 80, "apps/c/*": 70, "apps/d": 50}
    pair = change(
        {COVERAGE: as_json({"floors": floors})},
        {
            COVERAGE: as_json({"floors": {"apps/a": 94, "apps/b": 81}}),
            "backend/apps/c/x.py": "",
        },
    )

    assert floor_problems(pair, "coverage", ["backend.json"]) == [
        f"{COVERAGE}: apps/a 95 -> 94",
        f"{COVERAGE}: the floor of apps/c/* is gone",
        f"{COVERAGE}: the floor of total is gone",
    ]


def test_the_floor_of_a_folder_s_modules_goes_with_the_last_of_them():
    """Its module became a package, which has a floor of its own."""
    pair = change(
        {COVERAGE: as_json({"floors": {"apps/c": 90, "apps/c/*": 91}})},
        {
            COVERAGE: as_json({"floors": {"apps/c": 90, "apps/c/x": 97}}),
            "backend/apps/c/__init__.py": "",
            "backend/apps/c/x/manager.py": "",
        },
    )

    assert floor_problems(pair, "coverage", ["backend.json"]) == []


def test_mutation_floors_of_a_workspace_follow_its_files():
    path = "scripts/repo_rules/mutation/client.json"
    pair = change(
        {path: as_json({"floors": {"src/api.ts": 100, "src/old.ts": 100}})},
        {path: as_json({"floors": {}}), "packages/client/src/api.ts": ""},
    )

    assert floor_problems(pair, "mutation", ["client.json"]) == [
        f"{path}: the floor of src/api.ts is gone"
    ]


PYPROJECT = "backend/pyproject.toml"


def test_files_stay_in_the_strict_list_and_settings_stay_strict():
    before = """
[tool.pyright]
typeCheckingMode = "standard"
reportPrivateUsage = "error"
enableTypeIgnoreComments = false
strictListInference = true
strict = ["common", "apps/a/x.py"]
[[tool.pyright.executionEnvironments]]
root = "tests"
reportMissingParameterType = "error"
"""
    after = """
[tool.pyright]
typeCheckingMode = "basic"
reportPrivateUsage = "warning"
enableTypeIgnoreComments = true
strictListInference = false
strict = ["common/*.py"]
[[tool.pyright.executionEnvironments]]
root = "tests"
reportMissingParameterType = "none"
"""
    files = {
        PYPROJECT: after,
        "backend/common/a.py": "",
        "backend/common/sub/b.py": "",
        "backend/apps/a/x.py": "",
    }

    assert pyright_problems(change({PYPROJECT: before}, files), ["backend"]) == [
        f"{PYPROJECT}: backend/apps/a/x.py left the Pyright strict list",
        f"{PYPROJECT}: backend/common/sub/b.py left the Pyright strict list",
        f"{PYPROJECT}: Pyright enableTypeIgnoreComments False -> True",
        f"{PYPROJECT}: Pyright reportPrivateUsage 'error' -> 'warning'",
        f"{PYPROJECT}: Pyright strictListInference True -> False",
        f"{PYPROJECT}: Pyright typeCheckingMode 'standard' -> 'basic'",
        f"{PYPROJECT} [tests]: Pyright reportMissingParameterType 'error' -> 'none'",
    ]


def test_a_consolidated_strict_list_keeps_its_files():
    files = {
        PYPROJECT: '[tool.pyright]\nstrict = ["common"]\n',
        "backend/common/a.py": "",
    }
    before = '[tool.pyright]\nstrict = ["common/a.py"]\n'

    assert pyright_problems(change({PYPROJECT: before}, files), ["backend"]) == []


def test_import_contracts_stay_exhaustive_and_unignored():
    before = """
[[tool.importlinter.contracts]]
name = "layers"
type = "layers"
exhaustive = true
[[tool.importlinter.contracts]]
name = "no cycles"
type = "acyclic_siblings"
"""
    after = """
[[tool.importlinter.contracts]]
name = "layers"
type = "layers"
ignore_imports = ["apps.a.services -> apps.b.api"]
"""
    pair = change({PYPROJECT: before}, {PYPROJECT: after})

    assert import_contract_problems(pair, ["backend"]) == [
        f"{PYPROJECT}: import contract 'layers' is no longer exhaustive",
        f"{PYPROJECT}: import contract 'no cycles' is gone",
        f"{PYPROJECT}: import contract 'layers' ignores 'apps.a.services -> apps.b.api'",
    ]


RUFF_BEFORE = """
[lint]
select = ["E", "PLR0911", "S", "TID"]
ignore = ["E501"]

[lint.per-file-ignores]
"**/tests/**" = ["S101"]

[lint.mccabe]
max-complexity = 10

[lint.pylint]
max-returns = 6

[lint.flake8-tidy-imports.banned-api]
"pickle".msg = "Unsafe."
"time.sleep".msg = "Await."
"""

RUFF_AFTER = """
[lint]
select = ["E", "PL", "S1", "TID"]
ignore = ["E501", "S105"]

[lint.per-file-ignores]
"**/tests/**" = ["S101", "S106"]
"app/x.py" = ["TID251"]

[lint.mccabe]
max-complexity = 12

[lint.flake8-tidy-imports.banned-api]
"pickle".msg = "Unsafe."
"""


def test_ruff_keeps_its_selection_ignores_budgets_and_bans():
    pair = change({"ruff.toml": RUFF_BEFORE}, {"ruff.toml": RUFF_AFTER})

    assert ruff_problems(pair) == [
        "ruff.toml: S is no longer selected",
        "ruff.toml: ignores S105",
        "ruff.toml: per-file ignore '**/tests/**' ignores S106",
        "ruff.toml: per-file ignore 'app/x.py' ignores TID251",
        "ruff.toml: lint.mccabe.max-complexity 10 -> 12",
        "ruff.toml: lint.pylint.max-returns 6 -> None",
        "ruff.toml: time.sleep is no longer banned",
    ]


def test_ruff_ignores_count_in_every_key_ruff_reads():
    before = '[lint]\npreview = true\nselect = ["C90", "S"]\n'
    after = (
        'ignore = ["S1"]\nextend-exclude = ["src/old/**"]\n'
        '[lint]\nselect = ["C90", "S"]\nextend-ignore = ["C901"]\n'
        '[lint.extend-per-file-ignores]\n"src/main.py" = ["S603"]\n'
        '[extend-per-file-ignores]\n"src/x.py" = ["S108"]\n'
    )
    pair = change({"ruff.toml": before}, {"ruff.toml": after})

    assert ruff_problems(pair) == [
        "ruff.toml: lint.preview is off (selected preview rules stop)",
        "ruff.toml: ignores C901",
        "ruff.toml: ignores S1",
        "ruff.toml: per-file ignore 'src/main.py' ignores S603",
        "ruff.toml: per-file ignore 'src/x.py' ignores S108",
        "ruff.toml: excludes 'src/old/**'",
    ]


@pytest.mark.parametrize(
    ("before", "after", "problems"),
    [
        (
            "pep257",
            "google",
            ["ruff.toml: lint.pydocstyle.convention 'pep257' -> 'google'"],
        ),
        (None, "numpy", ["ruff.toml: lint.pydocstyle.convention None -> 'numpy'"]),
        ("pep257", None, []),
        ("pep257", "pep257", []),
    ],
)
def test_the_docstring_convention_does_not_change(
    before: str | None, after: str | None, problems: list[str]
):
    def config(convention: str | None) -> str:
        table = (
            f'[lint.pydocstyle]\nconvention = "{convention}"\n' if convention else ""
        )
        return f'[lint]\nselect = ["D"]\n{table}'

    pair = change({"ruff.toml": config(before)}, {"ruff.toml": config(after)})

    assert ruff_problems(pair) == problems


def test_no_strictest_typescript_option_changes():
    path = "tsconfig.strictest.json"
    options = {"strict": True, "allowUnreachableCode": False, "noUnusedLocals": True}
    loosened = {
        "strict": True,
        "allowUnreachableCode": True,
        "exactOptionalPropertyTypes": True,
    }
    pair = change(
        {path: as_json({"compilerOptions": options})},
        {path: as_json({"compilerOptions": loosened})},
    )

    assert tsconfig_problems(pair) == [
        f"{path}: allowUnreachableCode False -> True",
        f"{path}: noUnusedLocals True -> None",
    ]


def test_dependency_cruiser_keeps_every_rule_as_an_error():
    path = ".dependency-cruiser.cjs"
    before = (
        'forbidden: [{ name: "no-circular", severity: "error" },\n'
        '  ...layerRules("webapp-layers", LAYERS),\n'
        '  { name: "no-orphans", severity: "error" }]'
    )
    after = 'forbidden: [{ name: "no-circular", severity: "warn" }]'
    pair = change({path: before}, {path: after})

    assert dependency_rule_problems(pair) == [
        f"{path}: rule 'no-orphans' is gone",
        f"{path}: rule 'webapp-layers' is gone",
        f"{path}: a rule is no longer an error",
    ]


def test_stryker_keeps_its_modules_and_floor():
    path = "stryker.webapp.config.mjs"
    before = (
        'strykerConfig({\n  mutate: [\n    "webapp/src/lib/a.ts",\n'
        '    "webapp/src/lib/b.ts",\n  ],\n  floor: 95,\n});'
    )
    after = 'strykerConfig({\n  mutate: [\n    "webapp/src/lib/a.ts",\n  ],\n  floor: 90,\n});'

    assert stryker_problems(change({path: before}, {path: after}), [path]) == [
        f"{path}: no longer mutates webapp/src/lib/b.ts",
        f"{path}: floor 95 -> 90",
    ]


EQUIVALENTS = "backend/mutation-equivalents.json"
ENTRY = {"mutation": ["- a", "+ b"], "reason": "r"}


def test_a_new_equivalent_needs_its_module_or_the_mutation_setup_changed():
    before = {EQUIVALENTS: as_json({}), PYPROJECT: "[tool.mutmut]\nonly_mutate = []\n"}
    after = {
        EQUIVALENTS: as_json(
            {"apps.a.service.x_f__mutmut_1": ENTRY, "common.utils.x_g__mutmut_2": ENTRY}
        ),
        PYPROJECT: before[PYPROJECT],
    }

    pair = change(before, after, ("backend/apps/a/service.py",))
    assert equivalent_problems(pair) == [
        (
            f"{EQUIVALENTS}: common.utils.x_g__mutmut_2 is new, but "
            "backend/common/utils.py is unchanged"
        )
    ]
    widened = {**after, PYPROJECT: '[tool.mutmut]\nonly_mutate = ["common/utils.py"]\n'}
    assert equivalent_problems(change(before, widened)) == []


def test_a_new_typescript_equivalent_names_its_file():
    path = "webapp/mutation-equivalents.json"
    name = "src/lib/a.ts:3:7 StringLiteral: x"
    pair = change({path: as_json({})}, {path: as_json({name: ENTRY})})

    assert equivalent_problems(pair) == [
        f"{path}: {name} is new, but webapp/src/lib/a.ts is unchanged"
    ]
    touched = change(
        {path: as_json({})}, {path: as_json({name: ENTRY})}, ("webapp/src/lib/a.ts",)
    )
    assert equivalent_problems(touched) == []


@pytest.mark.parametrize(
    ("setup", "lifted"),
    [
        ("stryker.webapp.config.mjs", True),
        ("stryker.shared.mjs", True),
        ("patches/@stryker-mutator+core+10.1.1.patch", True),
        ("stryker.client.config.mjs", False),
        ("stryker.mobile.config.mjs", False),
        ("patches/expo-file-system+57.0.7.patch", False),
    ],
)
def test_only_the_projects_own_stryker_setup_lifts_the_equivalent_check(
    setup: str, lifted: bool
):
    path = "webapp/mutation-equivalents.json"
    name = "src/lib/a.ts:3:7 StringLiteral: x"
    pair = change({path: as_json({})}, {path: as_json({name: ENTRY})}, (setup,))

    assert (equivalent_problems(pair) == []) is lifted


def test_allowlists_may_only_shrink():
    module = "scripts/repo_rules/word_ban.py"
    before = 'ALLOWLIST: tuple[Entry, ...] = (\n    Entry("a.py", "reason"),\n)\n'
    after = (
        'ALLOWLIST: tuple[Entry, ...] = (\n    Entry("a.py", "other reason"),\n'
        '    Entry(path="b.py", reason="r"),\n)\n'
    )
    tools_before = """
[tool.vulture]
ignore_names = ["ready"]
[tool.coverage.run]
omit = []
[tool.deptry.per_rule_ignores]
DEP002 = ["uvicorn"]
[tool.pytest.ini_options]
addopts = ["--strict-markers", "-p", "randomly"]
filterwarnings = ["error"]
xfail_strict = true
"""
    tools_after = """
[tool.vulture]
ignore_names = ["ready", "handle_*"]
[tool.coverage.run]
omit = ["*/vendor_copy/*"]
[tool.deptry.per_rule_ignores]
DEP002 = ["uvicorn", "requests"]
[tool.pytest.ini_options]
addopts = ["-p", "randomly"]
filterwarnings = ["ignore::DeprecationWarning"]
"""
    pair = change(
        {module: before, PYPROJECT: tools_before},
        {module: after, PYPROJECT: tools_after},
    )

    assert allowlist_problems(pair, ["backend"]) == [
        f"{module}: ALLOWLIST allows 'b.py'",
        f"{PYPROJECT}: tool.vulture.ignore_names adds 'handle_*'",
        f"{PYPROJECT}: tool.coverage.run.omit adds '*/vendor_copy/*'",
        f"{PYPROJECT}: tool.pytest.ini_options.addopts drops '--strict-markers'",
        f"{PYPROJECT}: deptry DEP002 ignores 'requests'",
        f"{PYPROJECT}: filterwarnings adds 'ignore::DeprecationWarning'",
        f"{PYPROJECT}: warnings no longer fail the tests",
        f"{PYPROJECT}: xfail_strict is off",
    ]


def test_a_renamed_allowlist_is_reported():
    files = {
        "scripts/repo_rules/word_ban.py": "ALLOWLIST: tuple[str, ...] = ()\n",
        "scripts/repo_rules/file_size.py": "EXCEPTIONS_RENAMED = ()\n",
    }

    problems = missing_allowlists(files.get)

    assert "scripts/repo_rules/word_ban.py: no module-level ALLOWLIST" not in str(
        problems
    )
    assert (
        "scripts/repo_rules/file_size.py: no module-level EXCEPTIONS "
        "(update ratchets.ALLOWLISTS)"
    ) in problems


def test_a_tool_new_since_the_base_starts_its_allowlist():
    pair = change(
        {PYPROJECT: '[tool.ruff]\nextend = "../ruff.toml"\n'},
        {PYPROJECT: '[tool.vulture]\nignore_names = ["ready"]\n'},
    )

    assert allowlist_problems(pair, ["backend"]) == []


def test_every_check_runs_over_the_whole_change():
    before = {BUDGET: as_json({"noqa": 1}), "ruff.toml": RUFF_BEFORE}
    after = {BUDGET: as_json({"noqa": 2}), "ruff.toml": RUFF_BEFORE}

    assert problems_of(change(before, after)) == [
        f"{BUDGET}: noqa 1 -> 2 (a budget may only shrink)"
    ]
    assert problems_of(change(before, before)) == []


def test_the_scripts_pyright_settings_are_ratcheted_too():
    config = "scripts/pyproject.toml"
    before = {config: '[tool.pyright]\nstrict = ["repo_rules/*.py"]\n'}
    after = {config: "[tool.pyright]\nstrict = []\n", "scripts/repo_rules/a.py": ""}

    assert problems_of(change(before, after)) == [
        f"{config}: scripts/repo_rules/a.py left the Pyright strict list"
    ]


def test_every_python_project_has_its_lists_ratcheted():
    config = "packages/computer-use/pyproject.toml"
    before = {config: '[tool.vulture]\npaths = ["native"]\n'}
    after = {config: '[tool.vulture]\npaths = ["native"]\nignore_names = ["probe_*"]\n'}

    assert problems_of(change(before, after)) == [
        f"{config}: tool.vulture.ignore_names adds 'probe_*'"
    ]
    assert pyprojects(
        [config, "scripts/pyproject.toml", "pyproject.toml", "x.toml"]
    ) == [
        "packages/computer-use",
        "scripts",
    ]


@pytest.mark.parametrize(
    ("texts", "reasons"),
    [
        (
            ["Fix things.\n\nRATCHET-RELAX: the rule misfires on generated code\n"],
            ["the rule misfires on generated code"],
        ),
        (["RATCHET-RELAX:\n", "no override here"], []),
        (["body\n  RATCHET-RELAX: one", "RATCHET-RELAX: two"], ["one", "two"]),
    ],
)
def test_an_override_is_a_reasoned_relax_line(texts, reasons):
    assert relax_reasons(texts) == reasons

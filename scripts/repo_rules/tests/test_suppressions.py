import json
from collections import Counter

import pytest

from repo_rules.suppressions import (
    check_budgets,
    count_by_project,
    format_budget,
    load_budgets,
    project_of,
    scan,
)


def kinds(path: str, text: str) -> list[tuple[str, bool]]:
    return [(item.kind, item.valid) for item in scan(path, text)]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("x = run(argv)  # noqa: S603 -- fixed argv, no shell", ("noqa", True)),
        ("from a import *  # noqa: F403, F401 -- settings layer", ("noqa", True)),
        ("x = 1  # noqa", ("noqa", False)),
        ("x = 1  # noqa: E501", ("noqa", False)),
        ("x = 1  # noqa: E501 - single dash", ("noqa", False)),
        ("x = a._b  # pyright: ignore[reportPrivateUsage] -- test seam", ("pyright-ignore", True)),
        ("x = a._b  # pyright: ignore -- no rule", ("pyright-ignore", False)),
        ("x = a._b  # pyright: ignore[reportPrivateUsage]", ("pyright-ignore", False)),
        ("except OSError:  # pragma: no cover -- platform guard", ("pragma-no-cover", True)),
        ("except OSError:  # pragma: no cover", ("pragma-no-cover", False)),
        ("x = f()  # type: ignore[attr-defined]", ("type-ignore", False)),
        ("x = f()  # type: ignore -- with a reason", ("type-ignore", False)),
        ("# ruff: noqa: F811", ("file-noqa", False)),
        ("# flake8: noqa", ("file-noqa", False)),
        ("# pyright: basic", ("pyright-file-config", False)),
        ("# pyright: reportPrivateUsage=false", ("pyright-file-config", False)),
    ],
)  # fmt: skip
def test_python_suppressions_are_classified(line, expected):
    assert kinds("backend/app.py", line + "\n") == [expected]


def test_python_strings_and_prose_are_not_suppressions():
    text = (
        "\n".join(
            [
                'MARKER = "# noqa: E501"',
                "# Ruff reads noqa comments; this sentence is not one.",
                "# pyright: strict",
                "value = 1  # an ordinary comment",
            ]
        )
        + "\n"
    )

    assert kinds("runner/src/a.py", text) == []


def test_several_directives_in_one_python_comment_count_separately():
    text = "import x  # type: ignore[import]  # noqa: F401 -- side effect\n"

    assert kinds("runner/src/a.py", text) == [("type-ignore", False), ("noqa", True)]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("// eslint-disable-next-line no-console -- CLI output", ("eslint-disable", True)),
        ("}, [a]); // eslint-disable-line react-hooks/exhaustive-deps -- once", ("eslint-disable", True)),
        ("/* eslint-disable @typescript-eslint/no-explicit-any -- generated */", ("eslint-disable", True)),
        ("<!-- eslint-disable-next-line vue/no-v-html -- sanitized -->", ("eslint-disable", True)),
        ("// eslint-disable-next-line react-hooks/exhaustive-deps", ("eslint-disable", False)),
        ("/* eslint-disable */", ("eslint-disable", False)),
        ("// eslint-disable-next-line -- no rule named", ("eslint-disable", False)),
        ("// @ts-expect-error -- plain Node script without types", ("ts-expect-error", True)),
        ("// @ts-expect-error the fixture is partial", ("ts-expect-error", True)),
        ("// @ts-expect-error", ("ts-expect-error", False)),
        ("// @ts-ignore -- with a reason", ("ts-ignore", False)),
        ("// @ts-nocheck", ("ts-nocheck", False)),
        ("/* istanbul ignore next -- platform branch */", ("istanbul-ignore", True)),
        ("/* istanbul ignore next */", ("istanbul-ignore", False)),
        ("/* c8 ignore next 3 -- platform branch */", ("c8-ignore", True)),
        ("/* v8 ignore start */", ("v8-ignore", False)),
        ("/** @ts-ignore */", ("ts-ignore", False)),
        ("/** v8 ignore next */", ("v8-ignore", False)),
        ("/** istanbul ignore next -- platform branch */", ("istanbul-ignore", True)),
        ("// c8 ignore next", ("c8-ignore", False)),
        ("/* node:coverage ignore next */", ("node-coverage-ignore", False)),
        ("/* node:coverage ignore next -- platform branch */", ("node-coverage-ignore", True)),
        ('const hint = "v8 ignore start";', ("v8-ignore", False)),
        ("// Stryker disable next-line all: equivalent", ("stryker-disable", False)),
        ("const data = parse(); // Stryker disable next-line all: probe", ("stryker-disable", False)),
        ("/* Stryker disable ConditionalExpression */", ("stryker-disable", False)),
        ("{/* Stryker disable all */}", ("stryker-disable", False)),
        ("Stryker disable all", ("stryker-disable", False)),
        ("//Stryker disable StringLiteral", ("stryker-disable", False)),
    ],
)  # fmt: skip
def test_script_suppressions_are_classified(line, expected):
    assert kinds("webapp/src/a.ts", line + "\n") == [expected]


def test_script_strings_are_not_suppressions():
    text = 'const allow = ["eslint-disable-next-line", "eslint-disable-line"];\n'

    assert kinds("eslint.shared.ts", text) == []


def test_stryker_restore_and_prose_are_no_disable_comments():
    text = "// Stryker restore all\nconst tool = 'Stryker disables nothing here';\n"

    assert kinds("packages/client/src/api.ts", text) == []


VUE = """\
<template>
  <!-- @vue-ignore -->
  <p>{{ title.toFixed(1) }}</p>
  <!--@vue-skip-->
  <p>{{ title.missing }}</p>
  <!--
    @vue-ignore
  -->
  <p>{{ title.other }}</p>
  <!-- @vue-expect-error -- the slot props are untyped upstream -->
  <slot :probe="title.a" />
  <!-- @vue-expect-error the slot props are untyped upstream -->
  <slot :probe="title.b" />
  <!-- @vue-expect-error -->
  <slot :probe="title.c" />
  <!-- @vue-generic {T extends string} -->
  <!-- @vue-ignored is no directive, nor is @vue-ignore later in a comment -->
  <!-- eslint-disable-next-line vue/no-v-html -- sanitized -->
  <div v-html="html" />
</template>
"""


def test_vue_template_directives_count_in_every_comment_vue_tsc_reads():
    found = [
        (item.line, item.kind, item.valid) for item in scan("webapp/src/A.vue", VUE)
    ]

    assert found == [
        (2, "vue-ignore", False),
        (4, "vue-skip", False),
        (7, "vue-ignore", False),
        (10, "vue-expect-error", True),
        (12, "vue-expect-error", True),
        (14, "vue-expect-error", False),
        (16, "vue-generic", False),
        (18, "eslint-disable", True),
    ]
    assert str(scan("webapp/src/A.vue", VUE)[2]) == (
        "webapp/src/A.vue:7: vue-ignore never allowed: <!-- @vue-ignore"
    )


def test_vue_generic_type_arguments_are_never_allowed():
    text = "<template>\n  <!--\n    @vue-generic {any}\n  -->\n  <List :items />\n</template>\n"

    assert [
        (item.line, item.kind, item.valid) for item in scan("webapp/src/A.vue", text)
    ] == [(3, "vue-generic", False)]
    assert str(scan("webapp/src/A.vue", text)[0]) == (
        "webapp/src/A.vue:3: vue-generic never allowed: <!-- @vue-generic {any}"
    )


def test_vue_template_directives_count_only_in_vue_files():
    assert kinds("webapp/src/a.ts", "const t = '<!-- @vue-ignore -->';\n") == []


def test_files_belong_to_the_longest_matching_project():
    assert project_of("backend/apps/a.py") == "backend"
    assert project_of("packages/client/src/a.ts") == "packages/client"
    assert project_of("packages/computer-use/native/a.py") == "packages/computer-use"
    assert project_of("eslint.shared.ts") == "root"


def _counts(*paths_and_lines: tuple[str, str]) -> dict[str, Counter[str]]:
    found = [item for path, line in paths_and_lines for item in scan(path, line + "\n")]
    return count_by_project(found)


def test_counts_matching_the_budget_pass():
    counts = _counts(("backend/a.py", "x = 1  # noqa: E402 -- after setup"))

    assert check_budgets(counts, {"backend": {"noqa": 1}}, ["backend"]) == []


def test_forbidden_kinds_are_not_budgeted():
    counts = _counts(("backend/a.py", "x = f()  # type: ignore"))

    assert check_budgets(counts, {"backend": {}}, ["backend"]) == []


def test_a_count_above_the_budget_fails():
    counts = _counts(
        ("backend/a.py", "x = 1  # noqa: E402 -- after setup"),
        ("backend/b.py", "y = 1  # noqa: E402 -- after setup"),
    )

    assert check_budgets(counts, {"backend": {"noqa": 1}}, ["backend"]) == [
        "backend: 2 noqa suppressions, budget 1: fix the code instead of suppressing"
    ]


def test_a_count_below_the_budget_fails_until_the_budget_is_lowered():
    counts = _counts(("mobile/a.ts", "// @ts-expect-error -- untyped script"))
    budgets = {"mobile": {"ts-expect-error": 2}}

    assert check_budgets(counts, budgets, ["mobile"]) == [
        (
            "mobile: 1 ts-expect-error suppressions, budget 2: lower the budget in "
            "budgets/mobile.json to 1"
        )
    ]


def test_missing_unknown_and_malformed_budgets_fail():
    counts = _counts(("packages/client/src/a.ts", "// eslint-disable-line a -- b"))
    budgets = {"gone": {}, "webapp": {"eslint-disabled": 1}}

    assert check_budgets(counts, budgets, ["packages/client", "webapp"]) == [
        "budgets/gone.json: no such project with code files",
        "budgets/packages-client.json: missing budget file for packages/client",
        "budgets/webapp.json: unknown kind 'eslint-disabled'",
    ]


@pytest.mark.parametrize("content", ['["noqa"]', '{"noqa": "3"}', '{"noqa": -1}'])
def test_malformed_budget_files_are_rejected(tmp_path, content):
    (tmp_path / "runner.json").write_text(content)

    with pytest.raises(TypeError):
        load_budgets(tmp_path)


def test_budget_files_round_trip(tmp_path):
    counts = _counts(
        ("runner/a.py", "x = 1  # noqa: E402 -- after setup"),
        ("runner/b.py", "except OSError:  # pragma: no cover -- platform guard"),
    )
    (tmp_path / "runner.json").write_text(format_budget(counts["runner"]))

    assert json.loads((tmp_path / "runner.json").read_text()) == {
        "noqa": 1,
        "pragma-no-cover": 1,
    }
    assert check_budgets(counts, load_budgets(tmp_path), ["runner"]) == []

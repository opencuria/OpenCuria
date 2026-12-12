from pathlib import Path

import pytest

from repo_rules.clones import (
    Clone,
    Fragment,
    Report,
    expected_lines,
    import_lines,
    import_only,
    parse_report,
    real_clones,
    scan_problems,
)
from repo_rules.duplicates import TEST_FILES

PYTHON = """\
from __future__ import annotations

import uuid
from typing import (
    Any,
    Literal,
)

# Models of the app.
from django.db import models


class Thing(models.Model):
    name = models.TextField()
"""

TYPESCRIPT = """\
import { ref } from "vue";
import {
  computed,
  watch,
} from "vue";
import "./styles.css";
import type { Workspace } from "@opencuria/client/types";

/** A store. */
export function useThing(): void {
  const value = ref(0);
}
"""

KOTLIN = """\
package expo.modules.example

import android.content.Context
import expo.modules.kotlin.AppContext

/** A view. */
class ExampleView(context: Context, appContext: AppContext) : ExpoView(context, appContext) {
  override val shouldUseAndroidLayout = true
}
"""


def test_python_import_lines_cover_multi_line_imports():
    assert import_lines("app/models.py", PYTHON) == frozenset({1, 3, 4, 5, 6, 7, 10})


def test_typescript_import_lines_cover_multi_line_and_side_effect_imports():
    assert import_lines("src/store.ts", TYPESCRIPT) == frozenset({1, 2, 3, 4, 5, 6, 7})
    assert import_lines("src/View.vue", TYPESCRIPT) == frozenset(range(1, 8))


EXPRESSIONS = """\
import { ref } from "vue";
import settings = require("./settings");

const base =
  import.meta.env.BASE_URL;
export const load = (): Promise<unknown> =>
  import("./View.vue");
export function useThing(): void {
  const value = ref(base);
}
"""


def test_dynamic_imports_and_import_meta_are_code_not_imports():
    assert import_lines("src/store.ts", EXPRESSIONS) == frozenset({1, 2})
    assert not import_only(Fragment("src/store.ts", 4, 11), EXPRESSIONS)
    assert not import_only(Fragment("src/store.ts", 7, 11), EXPRESSIONS)


def test_native_import_lines_are_import_and_package_lines():
    assert import_lines("Example.kt", KOTLIN) == frozenset({1, 3, 4})


def test_a_fragment_of_imports_comments_and_blanks_is_an_import_list():
    assert import_only(Fragment("app/models.py", 3, 10), PYTHON)
    assert import_only(Fragment("src/store.ts", 1, 9), TYPESCRIPT)
    assert import_only(Fragment("Example.kt", 1, 6), KOTLIN)


def test_a_fragment_starting_inside_a_multi_line_import_is_an_import_list():
    assert import_only(Fragment("app/models.py", 5, 10), PYTHON)
    assert import_only(Fragment("src/store.ts", 3, 7), TYPESCRIPT)


def test_one_line_of_code_keeps_the_clone():
    assert not import_only(Fragment("app/models.py", 3, 13), PYTHON)
    assert not import_only(Fragment("src/store.ts", 1, 10), TYPESCRIPT)
    assert not import_only(Fragment("Example.kt", 1, 7), KOTLIN)


def test_comments_alone_are_not_an_import_list():
    assert not import_only(Fragment("app/models.py", 9, 9), PYTHON)


def test_a_type_checking_block_of_imports_belongs_to_the_import_list():
    text = (
        "import uuid\n"
        "if TYPE_CHECKING:\n"
        "    from x import Y\n"
        "if typing.TYPE_CHECKING:\n"
        "    import z\n"
        "if TYPE_CHECKING:\n"
        "    Alias = int\n"
    )
    assert import_lines("a.py", text) == frozenset({1, 2, 3, 4, 5})


def test_unparsable_python_has_no_import_lines():
    assert import_lines("broken.py", "import os\ndef (:\n") == frozenset()


STATISTICS = {"formats": {"python": {"lines": 120, "sources": 2}}, "total": {}}


def test_parse_report_reads_the_jscpd_json():
    report = {
        "duplicates": [
            {
                "format": "python",
                "tokens": 55,
                "firstFile": {"name": "a.py", "start": 1, "end": 6},
                "secondFile": {"name": "b.py", "start": 2, "end": 7},
            }
        ],
        "statistics": STATISTICS,
    }
    assert parse_report(report) == Report(
        [Clone("python", 55, Fragment("a.py", 1, 6), Fragment("b.py", 2, 7))],
        {"python": 120},
    )
    assert parse_report({"duplicates": [], "statistics": STATISTICS}).clones == []


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"statistics": STATISTICS},
        {"duplicates": {}, "statistics": STATISTICS},
        {"duplicates": []},
        {"duplicates": [], "statistics": {"total": {}}},
        {"duplicates": [], "statistics": {"formats": {"python": 3}}},
    ],
)
def test_a_report_without_its_clone_list_or_statistics_fails(report):
    with pytest.raises(TypeError, match="jscpd report"):
        parse_report(report)


def test_each_run_reads_the_tracked_files_of_its_scope():
    texts = {
        "app/a.py": "x = 1\n" * 10,
        "app/b.tsx": "const b = 1;\n" * 4,
        "app/tests/test_a.py": "y = 2\n" * 6,
        "gen/c.ts": "const c = 1;\n" * 7,
        "app/x.vue": None,
        "README.md": "text\n",
    }

    assert expected_lines(".jscpd.json", ["gen/**", *TEST_FILES], texts) == {
        "python": 10,
        "typescript": 0,
        "tsx": 4,
        "vue": 0,
        "kotlin": 0,
        "swift": 0,
    }
    assert expected_lines(".jscpd.tests.json", ["gen/**"], texts)["python"] == 6


def test_a_run_that_read_too_little_of_a_format_fails():
    expected = {"python": 1000, "tsx": 100, "swift": 0}

    assert scan_problems(".jscpd.json", {"python": 905, "tsx": 120}, expected) == []
    assert scan_problems(".jscpd.json", {"python": 899}, expected) == [
        (
            ".jscpd.json: jscpd read 899 of the 1000 tracked python lines in its "
            "scope; it no longer scans what the configuration names"
        ),
        (
            ".jscpd.json: jscpd read 0 of the 100 tracked tsx lines in its scope; "
            "it no longer scans what the configuration names"
        ),
    ]


def test_only_clones_that_are_import_lists_on_both_sides_are_dropped(tmp_path: Path):
    (tmp_path / "a.py").write_text(PYTHON)
    (tmp_path / "b.py").write_text(PYTHON)
    imports = Fragment("a.py", 3, 10)
    code = Fragment("b.py", 3, 13)
    both = Clone("python", 60, imports, Fragment("b.py", 3, 10))
    one_side = Clone("python", 60, imports, code)

    assert real_clones([both, one_side], tmp_path) == [one_side]

from repo_rules.stryker_sandbox import STRYKER_SHARED, sandbox_problems, shared_files

SHARED = 'const SHARED_FILES = [\n  "package.json",\n  "vitest.shared.ts",\n];\n'


def test_the_shared_files_are_read_from_their_array():
    assert shared_files(f"/** x */\n{SHARED}export const y = 1;") == [
        "package.json",
        "vitest.shared.ts",
    ]
    assert shared_files("const OTHER = ['a'];") == []


def test_every_module_a_shared_file_reaches_is_listed():
    texts: dict[str, str | None] = {
        STRYKER_SHARED: SHARED,
        "package.json": "{}",
        "vitest.shared.ts": (
            'import { relative } from "node:path";\n'
            'import { generatedIn } from "./generated";\n'
        ),
        "generated.ts": 'import type { X } from "./types.mjs";\nexport const a = 1;\n',
        "types.mjs": "export {};\n",
    }

    assert sandbox_problems(texts) == [
        (
            f"{STRYKER_SHARED}: vitest.shared.ts imports generated.ts; add it to "
            "SHARED_FILES (the sandbox has only the listed files)"
        ),
        (
            f"{STRYKER_SHARED}: generated.ts imports types.mjs; add it to "
            "SHARED_FILES (the sandbox has only the listed files)"
        ),
    ]
    listed = SHARED.replace(
        '"package.json",', '"generated.ts", "package.json", "types.mjs",'
    )
    assert sandbox_problems({**texts, STRYKER_SHARED: listed}) == []


def test_entries_without_their_file_and_a_missing_list_are_reported():
    texts: dict[str, str | None] = {STRYKER_SHARED: SHARED, "vitest.shared.ts": ""}

    assert sandbox_problems(texts) == [
        f"{STRYKER_SHARED}: SHARED_FILES names package.json, which is not tracked"
    ]
    assert sandbox_problems({STRYKER_SHARED: "export {};"}) == [
        f"{STRYKER_SHARED}: no SHARED_FILES array"
    ]
    assert sandbox_problems({}) == [f"{STRYKER_SHARED} is missing"]

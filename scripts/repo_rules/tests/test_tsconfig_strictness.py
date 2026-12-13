import json

from repo_rules.tsconfig_strictness import (
    STRICT_FAMILY,
    STRICTEST,
    parse_jsonc,
    script_problems,
    tsconfig_problems,
)

OPTIONS = {
    "strict": True,
    **dict.fromkeys(STRICT_FAMILY, True),
    "noUncheckedIndexedAccess": True,
    "allowUnreachableCode": False,
}


def _texts(**configs: object) -> dict[str, str | None]:
    texts: dict[str, str | None] = {STRICTEST: json.dumps({"compilerOptions": OPTIONS})}
    texts.update({path: json.dumps(config) for path, config in configs.items()})
    return texts


def test_tsconfigs_are_read_with_comments_and_trailing_commas():
    text = """{
      // a comment with "quotes", and a comma,
      "extends": ["@vue/tsconfig/tsconfig.json", "../tsconfig.strictest.json",],
      /* block, ] */ "compilerOptions": {"paths": {"@/*": ["./src/*",]}, "url": "a//b,}",},
    }"""

    assert parse_jsonc(text) == {
        "extends": ["@vue/tsconfig/tsconfig.json", "../tsconfig.strictest.json"],
        "compilerOptions": {"paths": {"@/*": ["./src/*"]}, "url": "a//b,}"},
    }


def test_configs_that_reach_strictest_last_and_keep_its_options_pass():
    texts = _texts(
        **{
            "packages/tsconfig.base.json": {"extends": "../tsconfig.strictest.json"},
            "packages/a/tsconfig.src.json": {
                "extends": "../tsconfig.base",
                "compilerOptions": {"strict": True, "target": "ES2022"},
                "include": ["src/**/*.ts"],
            },
            "webapp/tsconfig.app.json": {
                "extends": [
                    "@vue/tsconfig/tsconfig.dom.json",
                    "../tsconfig.strictest.json",
                ],
                "include": ["src/**/*"],
            },
            "webapp/tsconfig.json": {"files": [], "references": [{"path": "./a"}]},
        }
    )

    assert tsconfig_problems(texts) == []


def test_a_project_that_drops_a_strictest_flag_fails():
    texts = _texts(
        **{
            "packages/tsconfig.base.json": {"extends": "../tsconfig.strictest.json"},
            "packages/client/tsconfig.src.json": {
                "extends": "../tsconfig.base.json",
                "compilerOptions": {
                    "noUncheckedIndexedAccess": False,
                    "strictNullChecks": False,
                },
                "include": ["src/**/*.ts"],
            },
        }
    )

    assert tsconfig_problems(texts) == [
        (
            "packages/client/tsconfig.src.json: noUncheckedIndexedAccess False "
            f"overrides {STRICTEST} (True)"
        ),
        (
            "packages/client/tsconfig.src.json: strictNullChecks False "
            f"overrides {STRICTEST} (True)"
        ),
    ]


def test_strictest_must_come_last_along_the_extends_chain():
    texts = _texts(
        **{
            "webapp/tsconfig.app.json": {
                "extends": [
                    "../tsconfig.strictest.json",
                    "@vue/tsconfig/tsconfig.json",
                ],
                "include": ["src/**/*"],
            },
            "webapp/tsconfig.vitest.json": {"extends": "./tsconfig.app.json"},
            "mobile/tsconfig.json": {"compilerOptions": {"strict": True}},
            "mobile/tsconfig.loop.json": {"extends": "./tsconfig.loop.json"},
        }
    )
    message = (
        "the last entry of extends must lead to tsconfig.strictest.json "
        "(TypeScript applies extends in order; the last one wins)"
    )

    assert tsconfig_problems(texts) == [
        f"mobile/tsconfig.json: {message}",
        f"mobile/tsconfig.loop.json: {message}",
        f"webapp/tsconfig.app.json: {message}",
        f"webapp/tsconfig.vitest.json: {message}",
    ]


def test_strictest_writes_out_every_flag_strict_implies():
    weak = {**OPTIONS, "strictNullChecks": None, "strict": False}
    texts: dict[str, str | None] = {STRICTEST: json.dumps({"compilerOptions": weak})}

    assert tsconfig_problems(texts) == [
        (
            f"{STRICTEST}: strictNullChecks must be true "
            "(a base listed before it could turn it off)"
        ),
        f"{STRICTEST}: strict must be true",
    ]
    assert tsconfig_problems({}) == [f"{STRICTEST} is missing"]


def test_type_check_scripts_pass_no_compiler_options():
    scripts = {
        "ok": "tsc --noEmit -p tsconfig.json && vue-tsc --build && npx tsc -b",
        "loose": "tsc --noEmit -p tsconfig.json --noUncheckedIndexedAccess false",
        "chained": "npm run x; npx vue-tsc --build --strict=false",
        "other": "eslint --max-warnings 0 . --strict",
    }
    texts: dict[str, str | None] = {
        "webapp/package.json": json.dumps({"scripts": scripts}),
        "webapp/tsconfig.json": "{}",
    }

    assert script_problems(texts) == [
        (
            "webapp/package.json: script 'chained' passes --strict=false to vue-tsc; "
            "compiler options belong in a tsconfig"
        ),
        (
            "webapp/package.json: script 'loose' passes --noUncheckedIndexedAccess "
            "to tsc; compiler options belong in a tsconfig"
        ),
    ]


def test_a_config_with_another_name_counts_as_a_tsconfig():
    # The verifier's probe: a copy of tsconfig.src.json under another name,
    # referenced by the solution, that tsc -b compiles with the flag off.
    source = {
        "extends": "../tsconfig.base.json",
        "compilerOptions": {"noUncheckedIndexedAccess": False},
        "include": ["src/**/*.ts"],
    }
    texts = _texts(
        **{
            "packages/tsconfig.base.json": {"extends": "../tsconfig.strictest.json"},
            "packages/client/tsconfig.json": {
                "files": [],
                "references": [{"path": "./src.config.json"}],
            },
            "packages/client/src.config.json": source,
            "packages/other/loose.json": source,
            "packages/other/data.json": {"options": {"compilerOptions": {}}},
        }
    )

    assert tsconfig_problems(texts) == [
        (
            "packages/client/src.config.json: noUncheckedIndexedAccess False "
            f"overrides {STRICTEST} (True)"
        ),
        (
            "packages/other/loose.json: noUncheckedIndexedAccess False "
            f"overrides {STRICTEST} (True)"
        ),
    ]


def test_configs_named_by_references_and_scripts_are_followed():
    # No compilerOptions of their own: only the reference or the command line
    # makes TypeScript read them, and a package base listed last wins.
    loose = {"extends": ["../tsconfig.strictest.json", "@vue/tsconfig"]}
    scripts = {
        "a": "tsc --noEmit -p build.json",
        "b": "npx vue-tsc --build --verbose ./b.json c",
        "c": "tsc --noEmit --project=./d.json && tsc -p ./e",
    }
    texts = _texts(
        **{
            "webapp/tsconfig.json": {"files": [], "references": [{"path": "./ref"}]},
            "webapp/ref/tsconfig.json": {"extends": "../chain.json"},
            "webapp/chain.json": loose,
            **{f"webapp/{name}": loose for name in ("build.json", "b.json", "d.json")},
            "webapp/c/tsconfig.json": loose,
            "webapp/e/tsconfig.json": loose,
            "webapp/unused.json": loose,
        }
    )
    texts["webapp/package.json"] = json.dumps({"scripts": scripts})
    message = (
        "the last entry of extends must lead to tsconfig.strictest.json "
        "(TypeScript applies extends in order; the last one wins)"
    )

    assert tsconfig_problems(texts) == [
        f"webapp/{path}: {message}"
        for path in (
            "b.json",
            "build.json",
            "c/tsconfig.json",
            "chain.json",
            "d.json",
            "e/tsconfig.json",
            "ref/tsconfig.json",
        )
    ]

import json

from repo_rules.prettier_scope import globbed_suffixes, problems

SCRIPTS = "ts,tsx,mts,cts,js,jsx,mjs,cjs,vue"
FULL = (
    f'prettier --check "*.{{{SCRIPTS}}}" '
    f'"{{webapp,mobile,packages,scripts}}/**/*.{{{SCRIPTS},css}}"'
)


def manifest(check: str, write: str | None = None) -> str:
    write = check.replace("--check", "--write") if write is None else write
    return json.dumps({"scripts": {"format": write, "format:check": check}})


def test_globs_name_their_suffixes():
    assert globbed_suffixes('prettier --check "*.{ts,mjs}" "a/**/*.{vue,css}"') == {
        "*": frozenset({".ts", ".mjs"}),
        "a/**/*": frozenset({".vue", ".css"}),
    }


def test_globs_over_every_script_suffix_pass():
    assert problems(manifest(FULL)) == []


def test_a_script_suffix_left_out_fails():
    narrow = FULL.replace("ts,tsx,mts,cts", "ts,tsx")

    assert problems(manifest(narrow)) == [
        "package.json: format:check leaves .cts, .mts out of *.{...}",
        (
            "package.json: format:check leaves .cts, .mts out of "
            "{webapp,mobile,packages,scripts}/**/*.{...}"
        ),
    ]


def test_format_must_write_what_format_check_checks():
    assert problems(manifest(FULL, 'prettier --write "*.{ts}"')) == [
        "package.json: format and format:check name different files"
    ]


def test_format_check_must_run_prettier_check():
    assert "does not run `prettier --check`" in problems(manifest("eslint ."))[0]

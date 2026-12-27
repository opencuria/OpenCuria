import pytest

from repo_rules.word_ban import AllowEntry, WordBan, find_banned


def banned(line: str) -> list[str]:
    return [line[start:end] for start, end in find_banned(line)]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("# Keep the legacy path for old clients.", ["legacy"]),
        ("LEGACY_CORNER = 0.22", ["LEGACY"]),
        ("def is_legacy(self):", ["legacy"]),
        ("const legacyCopy = true;", ["legacy"]),
        ("from six_compat import urlparse", ["compat"]),
        ('<input id="compat-base-url">', ["compat"]),
        ("import compat", ["compat"]),
        ("ReactCompat.render()", ["Compat"]),
        ("This field is deprecated.", ["deprecated"]),
        ("@deprecated('use b')", ["deprecated"]),
        ("Kept for backward compatibility.", ["backward compatibility"]),
        ("backwards-compatible payloads", ["backwards-compatible"]),
        ("BACKWARD_COMPAT = True", ["BACKWARD_COMPAT"]),
        ("backwardCompatible: true", ["backwardCompatible"]),
        ("# TODO: drop this branch", ["TODO"]),
        ("// FIXME later", ["FIXME"]),
        ("# XXX: unclear", ["XXX"]),
        ("/* HACK around the bug */", ["HACK"]),
        ("# a hack around the bug", ["hack"]),
        ("// Fixme: later", ["Fixme"]),
        ('@Deprecated("use b") fun old() = b()', ["Deprecated"]),
    ],
)
def test_banned_wording_is_found(line, expected):
    assert banned(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        'OPENAI_COMPATIBLE = "openai-compatible"',
        "Patch releases are compatible; incompatibility is reported.",
        "Compatibility with the platform API is checked.",
        "The todo tool keeps a TodoList; never bypass todo gates.",
        "TODO_KEY = 'todos'",
        "# TODO(#123): drop this branch",
        "# FIXME https://github.com/acme/app/issues/9",
        '  @Deprecated("Platform API") override fun onBackPressed() {}',
        'reportDeprecated = "error"',
        '"@typescript-eslint/no-deprecated": "error",',
        '#pragma clang diagnostic ignored "-Wdeprecated-implementations"',
        "warnings.simplefilter('error', DeprecationWarning)",
        "androidx.appcompat:appcompat:1.7.0",
        "The legacyish and compatriot words are other words.",
    ],
)
def test_clean_wording_passes(line):
    assert banned(line) == []


def test_deprecated_annotations_pass_only_on_overrides():
    ban = WordBan((), allowlist=())
    text = "\n".join(
        [
            '  @Deprecated("Forwarded to the app\'s React instance")',
            "  override fun onActivityResult(code: Int) {}",
            '  @Deprecated("Use start() instead")',
            "  fun begin() = start()",
        ]
    )

    ban.check("mobile/modules/x/android/Activity.kt", text + "\n")

    assert [(hit.line, hit.text) for hit in ban.hits] == [(3, "Deprecated")]


def test_the_path_itself_is_judged():
    ban = WordBan((), allowlist=())

    ban.check("backend/common/compat.py", "VALUE = 1\n")

    assert [str(hit) for hit in ban.hits] == [
        "backend/common/compat.py:0:16: banned wording 'compat'"
    ]


def test_hits_carry_path_line_and_column():
    ban = WordBan((), allowlist=())

    ban.check("webapp/src/a.ts", "const a = 1;\n// a legacy write\n")

    assert [str(hit) for hit in ban.hits] == [
        "webapp/src/a.ts:2:6: banned wording 'legacy'"
    ]


def test_binary_files_are_judged_by_path_only():
    ban = WordBan((), allowlist=())

    ban.check("mobile/assets/icon.png", None)

    assert ban.hits == []


def test_patch_files_are_judged_by_their_added_lines():
    patch = "\n".join(
        [
            "--- a/node_modules/x/legacy/Module.kt",
            "+++ b/node_modules/x/legacy/Module.kt",
            "@@ -1,3 +1,3 @@ class LegacyModule",
            "   // upstream legacy context",
            "-  // TODO: upstream removed line",
            "+  // our legacy addition",
        ]
    )
    ban = WordBan((), allowlist=())

    ban.check("patches/x+1.0.0.patch", patch)

    assert [(hit.line, hit.text) for hit in ban.hits] == [(6, "legacy")]


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("# LEGACY(old-frames): the first broker sent none.", []),
        ('"""LEGACY(old-frames): it has no positions."""', []),
        ("}  // LEGACY(old-frames), LEGACY(old-rows)", []),
        ("# LEGACY(other-frames): nobody registered it", ["LEGACY"]),
        ("# LEGACY(old-frames) keeps the legacy path", ["legacy"]),
        ("# LEGACY: the first broker sent none", ["LEGACY"]),
        ("# LEGACY (old-frames)", ["LEGACY"]),
        ("# legacy(old-frames)", ["legacy"]),
        ("# LEGACY(old-frames, old-rows)", ["LEGACY"]),
        ("# IS_LEGACY(old-frames)", ["LEGACY"]),
        ("[legacy.old-frames]", ["legacy"]),
    ],
)
def test_only_the_marker_of_a_registered_entry_is_accepted(line, found):
    ban = WordBan({"old-frames", "old-rows"}, allowlist=())

    ban.check("runner/src/frames.py", line + "\n")

    assert [hit.text for hit in ban.hits] == found


def test_the_register_names_its_entries_in_headers_only():
    ban = WordBan({"old-frames"}, allowlist=())

    ban.check(
        "compatibility.toml",
        "[legacy.old-frames]\n[legacy.other]\n# a legacy path\n# LEGACY(old-frames)\n",
    )

    assert [(hit.line, hit.text) for hit in ban.hits] == [
        (2, "legacy"),
        (3, "legacy"),
        (4, "LEGACY"),
    ]


def test_an_allowlist_entry_covers_only_its_files_and_text():
    entry = AllowEntry("mobile/**", r"\bViewCompat\b", "AndroidX class name")
    ban = WordBan((), allowlist=(entry,))

    ban.check("mobile/a/View.kt", "ViewCompat.getRootWindowInsets(view)\n")
    ban.check("mobile/a/Own.kt", "val fooCompat = ViewCompat.x\n")
    ban.check("webapp/src/a.ts", "ViewCompat.x\n")

    assert [(hit.path, hit.text) for hit in ban.hits] == [
        ("mobile/a/Own.kt", "Compat"),
        ("webapp/src/a.ts", "Compat"),
    ]
    assert ban.allowlist_problems() == []


def test_a_stale_allowlist_entry_fails():
    entry = AllowEntry("mobile/**", r"\bViewCompat\b", "AndroidX class name")
    ban = WordBan((), allowlist=(entry,))

    ban.check("mobile/a/View.kt", "val view = 1\n")

    assert ban.allowlist_problems() == [
        "mobile/** '\\\\bViewCompat\\\\b': stale entry, nothing uses it"
    ]


def test_an_allowlist_entry_without_a_reason_fails():
    entry = AllowEntry("mobile/**", r"\bViewCompat\b", "")
    ban = WordBan((), allowlist=(entry,))

    ban.check("mobile/a/View.kt", "ViewCompat.x\n")

    assert ban.allowlist_problems() == [
        "mobile/** '\\\\bViewCompat\\\\b': entry needs a reason"
    ]

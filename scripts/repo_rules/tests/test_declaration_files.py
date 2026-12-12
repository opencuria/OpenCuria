from repo_rules.declaration_files import DECLARATIONS, Declaration, declaration_problems


def test_only_listed_declaration_files_pass():
    listed = (Declaration("webapp/env.d.ts", "global augmentation"),)
    files = [
        "webapp/env.d.ts",
        "webapp/src/lib/shim.d.ts",
        "webapp/src/lib/real.ts",
        "packages/chat-core/src/generated/types.d.ts",
    ]

    assert declaration_problems(files, listed) == [
        (
            "webapp/src/lib/shim.d.ts: a hand-written .d.ts is not type-checked "
            "(skipLibCheck); move its code into a .ts module or list it with a "
            "reason in repo_rules.declaration_files"
        )
    ]


def test_stale_and_unreasoned_entries_fail():
    listed = (
        Declaration("webapp/env.d.ts", " "),
        Declaration("mobile/gone.d.ts", "shim"),
    )

    assert declaration_problems(["webapp/env.d.ts"], listed) == [
        "mobile/gone.d.ts: listed but not tracked; drop it",
        "webapp/env.d.ts: a listed declaration file needs a reason",
    ]


def test_every_shipped_entry_carries_a_reason():
    assert all(entry.reason.strip() for entry in DECLARATIONS)

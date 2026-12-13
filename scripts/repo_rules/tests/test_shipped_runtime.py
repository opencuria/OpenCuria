import json

from repo_rules.shipped_runtime import ASSET_FOLDER, version_problems


def _tree(version: str = "1.2.3") -> dict[str, str | None]:
    """A tree whose package, consumers and runner asset agree on *version*."""
    return {
        "packages/computer-use/package.json": json.dumps({"version": version}),
        "package-lock.json": json.dumps(
            {
                "packages": {
                    "": {"name": "root"},
                    "packages/computer-use": {"version": version},
                }
            }
        ),
        "packages/computer-use/src/protocol.ts": (
            f'import x from "y";\n\nexport const VERSION = "{version}";\n'
        ),
        "runner/src/runtime/artifacts/computer_use_artifact.py": (
            f'VERSION = "{version}"\nNODE_VERSION = "22.0.0"\n'
        ),
        "backend/apps/plugins/bundled/computer_use.py": f'VERSION = "{version}"\n',
        f"{ASSET_FOLDER}computer-use-{version}.tar.gz": None,
        f"{ASSET_FOLDER}computer-use-{version}.json": json.dumps(
            {
                "sha256": "0" * 64,
                "manifest": {"version": version, "files": {}},
            }
        ),
        f"{ASSET_FOLDER}computer-use-{version}.NOTICES.txt": "notices\n",
        f"{ASSET_FOLDER}novnc-1.7.0.tar.gz": None,
    }


def test_a_tree_that_ships_one_version_everywhere_passes():
    assert version_problems(_tree()) == []


def test_an_older_asset_left_behind_fails():
    tree = _tree()
    tree[f"{ASSET_FOLDER}computer-use-1.2.2.tar.gz"] = None
    tree[f"{ASSET_FOLDER}computer-use-1.2.2.json"] = "{}"

    assert version_problems(tree) == [
        (
            f"{ASSET_FOLDER}computer-use-1.2.2.*: stale asset, the package ships "
            "1.2.3; delete it"
        )
    ]


def test_a_missing_asset_file_fails():
    tree = _tree()
    del tree[f"{ASSET_FOLDER}computer-use-1.2.3.NOTICES.txt"]

    assert version_problems(tree) == [
        (
            f"{ASSET_FOLDER}computer-use-1.2.3.NOTICES.txt: missing; run build.mjs "
            "and pack.py"
        )
    ]


def test_a_bumped_package_without_a_new_asset_fails_on_every_consumer():
    tree = _tree()
    tree["packages/computer-use/package.json"] = json.dumps({"version": "1.3.0"})

    problems = version_problems(tree)

    assert problems[0].startswith("package-lock.json: packages/computer-use is 1.2.3")
    assert problems[1:4] == [
        "packages/computer-use/src/protocol.ts: names 1.2.3, the package ships 1.3.0",
        (
            "runner/src/runtime/artifacts/computer_use_artifact.py: names 1.2.3, the "
            "package ships 1.3.0"
        ),
        (
            "backend/apps/plugins/bundled/computer_use.py: names 1.2.3, the package "
            "ships 1.3.0"
        ),
    ]
    assert f"{ASSET_FOLDER}computer-use-1.2.3.*: stale asset" in problems[4]
    assert len(problems) == 8


def test_a_consumer_without_or_with_two_version_constants_fails():
    tree = _tree()
    tree["backend/apps/plugins/bundled/computer_use.py"] = 'NAME = "x"\n'
    tree["runner/src/runtime/artifacts/computer_use_artifact.py"] = (
        'VERSION = "1.2.3"\nVERSION = "1.2.3"\n'
    )

    assert version_problems(tree) == [
        (
            "runner/src/runtime/artifacts/computer_use_artifact.py: needs exactly one "
            "VERSION constant"
        ),
        (
            "backend/apps/plugins/bundled/computer_use.py: needs exactly one VERSION "
            "constant"
        ),
    ]


def test_an_asset_spec_of_another_version_fails():
    tree = _tree()
    tree[f"{ASSET_FOLDER}computer-use-1.2.3.json"] = json.dumps(
        {"manifest": {"version": "1.2.2"}}
    )

    assert version_problems(tree) == [
        (
            f"{ASSET_FOLDER}computer-use-1.2.3.json: its manifest does not name "
            "version 1.2.3"
        )
    ]


def test_a_package_without_a_version_fails():
    tree = _tree()
    tree["packages/computer-use/package.json"] = "{}"

    assert version_problems(tree) == ["packages/computer-use/package.json: no version"]


def test_an_unreadable_lockfile_counts_as_another_version():
    tree = _tree()
    tree["package-lock.json"] = "{"

    assert version_problems(tree) == [
        (
            "package-lock.json: packages/computer-use is None, the package is 1.2.3; "
            "run npm install"
        )
    ]

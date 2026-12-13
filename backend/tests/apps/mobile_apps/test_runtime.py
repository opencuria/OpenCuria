"""Tests for matching published apps' dependencies to the native runtime."""

from __future__ import annotations

import pytest

from apps.mobile_apps.runtime import (
    AppRuntime,
    app_runtime,
    compatible,
    dependency_warnings,
    range_allows,
)


def test_the_shipped_runtime_names_its_sdk_and_packages() -> None:
    """runtime.json is readable and names the Expo SDK."""
    runtime = app_runtime()

    assert runtime.sdk_major == int(runtime.sdk_version.split(".")[0])
    assert runtime.packages
    assert all(isinstance(version, str) for version in runtime.packages.values())


@pytest.mark.parametrize(
    ("spec", "version", "expected"),
    [
        ("1.2.3", "1.2.3", True),
        ("1.2.3", "1.2.4", False),
        ("v1.2.3", "1.2.3", True),
        ("~1.2.3", "1.2.9", True),
        ("~1.2.3", "1.3.0", False),
        ("~1.2.3", "1.2.2", False),
        ("^1.2.3", "1.9.0", True),
        ("^1.2.3", "2.0.0", False),
        ("^0.2.3", "0.2.9", True),
        ("^0.2.3", "0.3.0", False),
        ("^0.0.3", "0.0.4", False),
        ("1.x", "1.9.9", True),
        ("1.2.*", "1.3.0", False),
        ("*", "9.9.9", True),
        ("", "1.0.0", True),
        ("latest", "1.0.0", True),
        ("1.0.0 || 2.0.0", "1.0.0", None),
        ("github:user/repo", "1.0.0", None),
        ("next", "1.0.0", None),
        ("1.2.3", "not-a-version", None),
    ],
)
def test_npm_ranges_expo_projects_use(
    spec: str, version: str, expected: bool | None
) -> None:
    """Exact, ~, ^ and wildcards decide; other forms are undecidable."""
    assert range_allows(spec, version) is expected


@pytest.mark.parametrize(
    ("spec", "provided", "expected"),
    [
        ("~57.0.23", "57.0.22", True),
        ("^4.5.0", "4.9.1", False),
        ("4.5.2", "4.5.0", True),
        ("4.x", "4.9.1", True),
        ("5.x", "4.9.1", False),
        ("latest", "4.9.1", True),
    ],
)
def test_native_versions_must_share_major_and_minor(
    spec: str, provided: str, expected: bool | None
) -> None:
    """Patch releases keep native APIs; minor releases may not."""
    assert compatible(spec, provided) is expected


def test_dependency_warnings_name_mismatches_and_missing_native_modules() -> None:
    """Plain JavaScript packages and expo itself never warn."""
    runtime = AppRuntime(
        sdk_version="57.0.0",
        react_native_version="0.80.0",
        packages={"expo-camera": "17.0.5", "react-native-svg": "15.2.0"},
    )

    warnings = dependency_warnings(
        {
            "expo": "~56.0.0",
            "expo-camera": "~17.0.1",
            "react-native-svg": "^15.4.0",
            "expo-unknown-native": "1.0.0",
            "@acme/react-native-widget": "1.0.0",
            "lodash": "4.17.21",
        },
        runtime,
    )

    assert warnings == [
        (
            "@acme/react-native-widget is not part of the OpenCuria app runtime; "
            "the app fails where it uses native code from it."
        ),
        (
            "expo-unknown-native is not part of the OpenCuria app runtime; the app "
            "fails where it uses native code from it."
        ),
        (
            "react-native-svg@^15.4.0 does not match the runtime's 15.2.0; install "
            "it with `npx expo install react-native-svg`."
        ),
    ]

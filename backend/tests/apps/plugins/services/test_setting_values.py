"""Plugin setting definitions and values: types, required values, rendering.

Definitions get normalized keys and checked defaults and options. Values
are checked against their type; required ones must have a value or a
default. ``{{setting.KEY}}`` renders into server fields; a value rendered
into a URL must stay within one URL component, so it cannot redirect the
server to another host.
"""

from __future__ import annotations

import pytest

from apps.plugins.services.setting_values import (
    MAX_SETTINGS,
    SettingSpec,
    SettingValueError,
    check_value,
    missing_values,
    normalize_settings,
    referenced_keys,
    render_settings,
    resolve_values,
    setting_key,
    setup_environment,
    validate_values,
)


def _spec(
    key: str,
    kind: str = "text",
    *,
    required: bool = False,
    default: str = "",
    options: tuple[str, ...] = (),
) -> SettingSpec:
    return SettingSpec(
        key=key,
        label=key.title(),
        type=kind,
        required=required,
        default=default,
        options=options,
    )


SPECS = [
    _spec("site", "url", required=True),
    _spec("region", "select", default="eu", options=("eu", "us")),
    _spec("verbose", "boolean", required=True, default="false"),
    _spec("limit", "number"),
]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(" Site-URL ", "site_url"), ("region", "region"), ("a1_b", "a1_b")],
)
def test_setting_key_normalizes_keys(raw: str, expected: str) -> None:
    assert setting_key(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "1st", "_x", "a b", "a.b", "k" * 65])
def test_setting_key_refuses_other_names(raw: object) -> None:
    with pytest.raises(SettingValueError, match="must start with a letter"):
        setting_key(raw)


def test_normalize_settings_fills_labels_defaults_and_positions() -> None:
    settings = normalize_settings(
        [
            {"key": "Site", "label": "  ", "type": "url", "default": "https://a.test"},
            {"key": "region", "type": "select", "options": [" eu ", "", "us"]},
            {"key": "verbose", "type": "boolean", "required": 1},
        ]
    )

    assert settings == [
        {
            "key": "site",
            "label": "site",
            "description": "",
            "type": "url",
            "required": False,
            "default": "https://a.test",
            "options": [],
            "position": 0,
        },
        {
            "key": "region",
            "label": "region",
            "description": "",
            "type": "select",
            "required": False,
            "default": "",
            "options": ["eu", "us"],
            "position": 1,
        },
        {
            "key": "verbose",
            "label": "verbose",
            "description": "",
            "type": "boolean",
            "required": True,
            "default": "false",
            "options": [],
            "position": 2,
        },
    ]


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ([{"key": "a", "type": "secret"}], "unknown type 'secret'"),
        ([{"key": "a", "type": "select"}], "between 1 and"),
        ([{"key": "a", "type": "select", "options": ["x", "x"]}], "must be unique"),
        ([{"key": "a", "type": "url", "default": "http://a.test"}], "HTTPS URL"),
        ([{"key": "a", "type": "number", "default": "ten"}], "must be a number"),
        ([{"key": "a"}, {"key": "A"}], "Setting keys must be unique"),
        ([{"key": "a", "label": "x" * 256}], "at most 255 characters"),
        ([{"key": f"k{n}"} for n in range(MAX_SETTINGS + 1)], "at most 32 settings"),
    ],
)
def test_normalize_settings_refuses_invalid_definitions(
    items: list[dict[str, object]], message: str
) -> None:
    with pytest.raises(SettingValueError, match=message):
        normalize_settings(items)


@pytest.mark.parametrize(
    ("spec", "raw", "expected"),
    [
        (_spec("v", "boolean"), " Yes ", "true"),
        (_spec("v", "boolean"), "0", "false"),
        (_spec("v", "boolean"), None, "false"),
        (_spec("v", "number"), "-1.5", "-1.5"),
        (_spec("v", "url"), " https://wiki.test ", "https://wiki.test"),
        (_spec("v", "select", options=("eu", "us")), "us", "us"),
        (_spec("v", "select", options=("eu", "us")), "", ""),
        (_spec("v"), 42, "42"),
    ],
)
def test_check_value_returns_stored_text(
    spec: SettingSpec, raw: object, expected: str
) -> None:
    assert check_value(spec, raw) == expected


@pytest.mark.parametrize(
    ("spec", "raw", "message"),
    [
        (_spec("v", "boolean"), "maybe", "must be yes or no"),
        (_spec("v", "number"), "1e3", "must be a number"),
        (_spec("v", "url"), "http://wiki.test", "must be an HTTPS URL"),
        (_spec("v", "select", options=("eu", "us")), "ap", "one of the options"),
        (_spec("v"), "two\nlines", "line breaks"),
        (_spec("v"), "x" * 1025, "too long"),
    ],
)
def test_check_value_refuses_values_of_the_wrong_type(
    spec: SettingSpec, raw: str, message: str
) -> None:
    with pytest.raises(SettingValueError, match=message):
        check_value(spec, raw)


def test_resolve_values_falls_back_to_defaults() -> None:
    stored = {"site": "https://wiki.test", "region": "ap", "removed": "x"}

    assert resolve_values(SPECS, stored) == {
        "site": "https://wiki.test",
        "region": "eu",
        "verbose": "false",
        "limit": "",
    }
    assert resolve_values(SPECS, None)["region"] == "eu"


def test_validate_values_cleans_and_drops_empty_values() -> None:
    assert validate_values(
        SPECS,
        {"site": " https://wiki.test ", "verbose": "on", "limit": "", "region": None},
    ) == {"site": "https://wiki.test", "verbose": "true"}


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ({"site": "https://wiki.test", "token": "x", "other": "y"}, "other, token"),
        ({"region": "us"}, "Missing setting: Site"),
        ({"site": "https://wiki.test", "limit": "many"}, "must be a number"),
    ],
)
def test_validate_values_refuses_unknown_missing_and_invalid_values(
    given: dict[str, object], message: str
) -> None:
    with pytest.raises(SettingValueError, match=message):
        validate_values(SPECS, given)


def test_missing_values_names_required_settings_without_value() -> None:
    required = [*SPECS, _spec("project", required=True, default="main")]

    assert missing_values(required, {}) == ["Site"]
    assert missing_values(required, {"site": "https://wiki.test"}) == []


def test_referenced_keys_finds_setting_placeholders_only() -> None:
    text = "{{setting.site}}/{{ setting.region }}/{{credential.token}}/{{setting.Bad}}"

    assert referenced_keys(text) == ["site", "region"]
    assert referenced_keys(["{{setting.site}}"]) == []


def test_render_settings_replaces_placeholders() -> None:
    values = {"tenant": "acme-eu", "path": "a/b", "empty": ""}

    assert (
        render_settings(
            "https://{{ setting.tenant }}.wiki.test/{{setting.empty}}", values, url=True
        )
        == "https://acme-eu.wiki.test/"
    )
    assert render_settings("--path={{setting.path}}", values) == "--path=a/b"


@pytest.mark.parametrize(
    "value", ["evil.test/x", "user@evil.test", "evil.test:80", "a b"]
)
def test_render_settings_keeps_url_values_in_one_component(value: str) -> None:
    with pytest.raises(SettingValueError, match="cannot be used in a URL"):
        render_settings(
            "https://{{setting.tenant}}.wiki.test", {"tenant": value}, url=True
        )
    assert render_settings("{{setting.tenant}}", {"tenant": value}) == value


def test_render_settings_refuses_unknown_placeholders() -> None:
    with pytest.raises(SettingValueError, match="Unknown setting placeholder: nope"):
        render_settings("{{setting.nope}}", {"tenant": "acme"})


def test_setup_environment_names_variables_after_keys() -> None:
    assert setup_environment({"site_url": "https://wiki.test", "region": ""}) == {
        "OPENCURIA_SETTING_SITE_URL": "https://wiki.test",
        "OPENCURIA_SETTING_REGION": "",
    }

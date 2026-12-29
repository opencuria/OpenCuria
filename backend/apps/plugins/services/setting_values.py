"""Plugin settings: typed, non-secret values given per workspace.

A plugin declares settings (site URL, region, default project); the
workspace owner gives their values when enabling the plugin. MCP servers
reference them as ``{{setting.KEY}}`` in their URL, arguments, environment
and headers; setup scripts get them as ``OPENCURIA_SETTING_<KEY>``
environment variables. Secrets never go here: they are credential
requirements.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict, cast

from apps.plugins.enums import PluginSettingType

SETTING_PLACEHOLDER_RE = re.compile(r"\{\{\s*setting\.([a-z0-9_]{1,64})\s*\}\}")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
#: Values substituted into a URL stay within one URL component.
_URL_SAFE_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
MAX_SETTINGS = 32
MAX_VALUE_LENGTH = 1024
MAX_OPTIONS = 50
_TYPES = {choice.value for choice in PluginSettingType}
_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off", ""}


class SettingValueError(ValueError):
    """A setting definition or value is invalid."""


class SettingFields(TypedDict):
    """A validated setting definition, stored and serialized alike."""

    key: str
    label: str
    description: str
    type: str
    required: bool
    default: str
    options: list[str]
    position: int


@dataclass(frozen=True)
class SettingSpec:
    """What a value must look like (a stored definition, read-only)."""

    key: str
    label: str
    type: str
    required: bool
    default: str
    options: tuple[str, ...] = ()


def setting_key(raw: object) -> str:
    """Return a valid setting key: lowercase letters, digits, underscores."""
    key = str(raw or "").strip().lower().replace("-", "_")
    if not _KEY_RE.match(key):
        raise SettingValueError(
            f"Setting key {raw!r} must start with a letter and use only lowercase "
            "letters, digits and underscores"
        )
    return key


def _text(item: Mapping[str, object], name: str, limit: int) -> str:
    value = item.get(name)
    text = "" if value is None else str(value).strip()
    if len(text) > limit:
        raise SettingValueError(f"Setting {name} must be at most {limit} characters")
    return text


def _items(raw: object) -> list[object]:
    """Return the entries of a JSON list (anything else has none)."""
    if not isinstance(raw, list):
        return []
    return list(cast("list[object]", raw))


def _options(raw: object, kind: str) -> list[str]:
    if kind != PluginSettingType.SELECT.value:
        return []
    options = [str(value).strip() for value in _items(raw) if str(value).strip()]
    if not options or len(options) > MAX_OPTIONS:
        raise SettingValueError(
            f"A choice setting needs between 1 and {MAX_OPTIONS} options"
        )
    if len(set(options)) != len(options):
        raise SettingValueError("The options of a choice setting must be unique")
    return options


def normalize_setting(item: Mapping[str, object], index: int) -> SettingFields:
    """Validate one setting definition of a plugin."""
    key = setting_key(item.get("key"))
    kind = str(item.get("type") or PluginSettingType.TEXT.value)
    if kind not in _TYPES:
        raise SettingValueError(f"Setting {key} has an unknown type {kind!r}")
    options = _options(item.get("options"), kind)
    spec = SettingSpec(
        key=key,
        label=_text(item, "label", 255) or key,
        type=kind,
        required=bool(item.get("required")),
        default="",
        options=tuple(options),
    )
    raw_default = _text(item, "default", MAX_VALUE_LENGTH)
    default = check_value(spec, raw_default) if raw_default else ""
    if kind == PluginSettingType.BOOLEAN.value and not default:
        default = "false"
    return SettingFields(
        key=key,
        label=spec.label,
        description=_text(item, "description", 2000),
        type=kind,
        required=spec.required,
        default=default,
        options=options,
        position=index,
    )


def normalize_settings(items: Sequence[Mapping[str, object]]) -> list[SettingFields]:
    """Validate a plugin's setting list (unique keys, bounded)."""
    if len(items) > MAX_SETTINGS:
        raise SettingValueError(f"A plugin has at most {MAX_SETTINGS} settings")
    settings = [normalize_setting(item, index) for index, item in enumerate(items)]
    keys = [setting["key"] for setting in settings]
    if len(set(keys)) != len(keys):
        raise SettingValueError("Setting keys must be unique within a plugin")
    return settings


def check_value(spec: SettingSpec, raw: object) -> str:
    """Return *raw* as the stored text of a value of *spec*."""
    value = "" if raw is None else str(raw).strip()
    if len(value) > MAX_VALUE_LENGTH or "\x00" in value or "\n" in value:
        raise SettingValueError(f"{spec.label} is too long or has line breaks")
    if spec.type == PluginSettingType.BOOLEAN.value:
        lowered = value.lower()
        if lowered not in _TRUE | _FALSE:
            raise SettingValueError(f"{spec.label} must be yes or no")
        return "true" if lowered in _TRUE else "false"
    if not value:
        return ""
    if spec.type == PluginSettingType.NUMBER.value and not _NUMBER_RE.match(value):
        raise SettingValueError(f"{spec.label} must be a number")
    if spec.type == PluginSettingType.URL.value and not value.startswith("https://"):
        raise SettingValueError(f"{spec.label} must be an HTTPS URL")
    if spec.type == PluginSettingType.SELECT.value and value not in spec.options:
        raise SettingValueError(f"{spec.label} must be one of the options")
    return value


def resolve_values(
    specs: Sequence[SettingSpec], stored: Mapping[str, object] | None
) -> dict[str, str]:
    """Return every setting's value: the stored one, else its default.

    Values stored for removed settings are dropped; invalid stored values
    (the definition changed since) fall back to the default.
    """
    stored = stored or {}
    values: dict[str, str] = {}
    for spec in specs:
        raw = stored.get(spec.key)
        try:
            value = check_value(spec, raw) if raw not in (None, "") else ""
        except SettingValueError:
            value = ""
        values[spec.key] = value or spec.default
    return values


def validate_values(
    specs: Sequence[SettingSpec], given: Mapping[str, object]
) -> dict[str, str]:
    """Validate the values a workspace owner gives; required ones must be set.

    Raises:
        SettingValueError: For unknown keys, wrong types or missing values.
    """
    known = {spec.key: spec for spec in specs}
    unknown = sorted(set(given) - set(known))
    if unknown:
        raise SettingValueError(f"Unknown setting: {', '.join(unknown)}")
    values = {key: check_value(known[key], raw) for key, raw in given.items()}
    missing_values(specs, values, raise_error=True)
    return {key: value for key, value in values.items() if value}


def missing_values(
    specs: Sequence[SettingSpec],
    stored: Mapping[str, object] | None,
    *,
    raise_error: bool = False,
) -> list[str]:
    """Return the labels of required settings without value or default."""
    resolved = resolve_values(specs, stored)
    missing = [
        spec.label
        for spec in specs
        if spec.required
        and spec.type != PluginSettingType.BOOLEAN.value
        and not resolved.get(spec.key)
    ]
    if missing and raise_error:
        raise SettingValueError(f"Missing setting: {', '.join(missing)}")
    return missing


def referenced_keys(value: object) -> list[str]:
    """Return the ``{{setting.KEY}}`` keys referenced in *value*."""
    if not isinstance(value, str):
        return []
    return SETTING_PLACEHOLDER_RE.findall(value)


def render_settings(text: str, values: Mapping[str, str], *, url: bool = False) -> str:
    """Replace ``{{setting.KEY}}`` placeholders in *text* with *values*.

    In URLs a value must stay within one URL component (no ``/``, ``@``,
    ``:``), so a value cannot redirect a server to another host.

    Raises:
        SettingValueError: For an unknown key or a value unfit for a URL.
    """

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise SettingValueError(f"Unknown setting placeholder: {key}")
        value = values[key]
        if url and value and not _URL_SAFE_RE.match(value):
            raise SettingValueError(
                f"The value of setting {key} cannot be used in a URL"
            )
        return value

    return SETTING_PLACEHOLDER_RE.sub(replace, text)


def setup_environment(values: Mapping[str, str]) -> dict[str, str]:
    """Return the setting values as ``OPENCURIA_SETTING_<KEY>`` variables."""
    return {f"OPENCURIA_SETTING_{key.upper()}": value for key, value in values.items()}

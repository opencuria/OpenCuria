"""Import Claude Code plugins (``plugin.json``, marketplaces) into plugin drafts.

OpenCuria plugins are engine-independent, so only what works for every
engine is taken over:

- skills (folders) and commands (each becomes a skill),
- MCP servers (``.mcp.json`` or inline ``mcpServers``) as an ``mcpServers``
  config the editor reads; ``${user_config.KEY}`` becomes
  ``{{setting.KEY}}`` (or a secret for sensitive values),
- ``userConfig`` becomes settings, ``bin/`` a setup script,
- the marketplace category.

Hooks, subagents, output styles and LSP servers are left out with a notice.
Nothing is saved: the result fills the plugin editor, marked as not
reviewed by OpenCuria.
"""

from __future__ import annotations

import base64
import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from typing import cast
from urllib.parse import quote

from pydantic import JsonValue

from apps.plugins.services.setting_values import SettingFields, setting_key
from apps.plugins.services.skill_documents import parse_skill_markdown
from apps.plugins.services.skill_imports import (
    GitSource,
    ImportedSkill,
    SkillImportError,
    Tree,
    download_repository,
    folder_skill,
    parse_source,
    skill_dirs,
)

MANIFEST = ".claude-plugin/plugin.json"
MARKETPLACE = ".claude-plugin/marketplace.json"
#: Bytes of ``bin/`` files a generated setup script may embed.
MAX_BIN_BYTES = 40 * 1024
_USER_CONFIG_RE = re.compile(r"\$\{user_config\.([A-Za-z0-9_-]+)\}")
_PLUGIN_ROOT = "${CLAUDE_PLUGIN_ROOT}"
_CATEGORIES = {
    "development": "development",
    "deployment": "development",
    "migration": "development",
    "automation": "productivity",
    "productivity": "productivity",
    "database": "data",
    "monitoring": "monitoring",
    "security": "security",
    "design": "design",
    "testing": "testing",
    "communication": "communication",
}
_LEFT_OUT = {
    "hooks": "Hooks are not imported: OpenCuria's permission gates decide what runs",
    "agents": "Subagents are not imported yet",
    "outputStyles": "Output styles are not imported",
    "lspServers": "LSP servers are not imported",
}

JsonObject = dict[str, JsonValue]


@dataclass
class PluginImport:
    """A Claude Code plugin as plugin editor values (not saved)."""

    name: str
    description: str = ""
    category: str = ""
    website_url: str = ""
    repository_url: str = ""
    skills: list[ImportedSkill] = field(default_factory=list[ImportedSkill])
    mcp_config: JsonObject = field(default_factory=JsonObject)
    settings: list[SettingFields] = field(default_factory=list[SettingFields])
    setup_script_linux: str = ""
    notices: list[str] = field(default_factory=list[str])


def _json(tree: Tree, path: str) -> JsonObject | None:
    entry = tree.files.get(path)
    if entry is None:
        return None
    try:
        value: JsonValue = json.loads(entry[0].decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise SkillImportError(f"{path} is not valid JSON") from None
    return value if isinstance(value, dict) else None


def _text(value: JsonValue) -> str:
    return value.strip() if isinstance(value, str) else ""


def _https(value: JsonValue) -> str:
    text = _text(value)
    return text if text.startswith("https://") and len(text) <= 2048 else ""


def _paths(value: JsonValue, default: str) -> list[str]:
    """Return the plugin-relative folders a manifest field names."""
    raw: list[JsonValue] = (
        list(cast("list[JsonValue]", value)) if isinstance(value, list) else [value]
    )
    paths = [posixpath.normpath(_text(item)).strip("/") for item in raw if _text(item)]
    return [p for p in paths if p and not p.startswith("..")] or [default]


def _join(root: str, path: str) -> str:
    return posixpath.join(root, path).strip("/") if root else path


def _marketplace_entry(tree: Tree, wanted: str) -> JsonObject:
    market = _json(tree, MARKETPLACE)
    plugins = market.get("plugins") if market else None
    entries = [
        cast("JsonObject", item)
        for item in (
            cast("list[JsonValue]", plugins) if isinstance(plugins, list) else []
        )
        if isinstance(item, dict)
    ]
    if not entries:
        raise SkillImportError(
            "No Claude Code plugin (.claude-plugin/plugin.json) found"
        )
    if wanted:
        match = next((e for e in entries if _text(e.get("name")) == wanted), None)
        if match is None:
            raise SkillImportError(f"The marketplace has no plugin named {wanted!r}")
        return match
    if len(entries) == 1:
        return entries[0]
    names = ", ".join(sorted(_text(e.get("name")) for e in entries)[:20])
    raise SkillImportError(
        "This is a marketplace with several plugins; add the plugin name "
        f"(owner/repo/name). Plugins: {names}"
    )


class _ElsewhereError(Exception):
    """A marketplace entry points at another repository."""

    def __init__(self, source: GitSource, entry: JsonObject) -> None:
        super().__init__(source.owner)
        self.source = source
        self.entry = entry


def _external(entry: JsonObject) -> GitSource:
    """Return the GitHub repository a marketplace entry points at."""
    origin = entry.get("source")
    spec = cast("JsonObject", origin) if isinstance(origin, dict) else {}
    url = _https(spec.get("url"))
    repo = _text(spec.get("repo")) or (
        url.removeprefix("https://github.com/").removesuffix(".git")
        if url.startswith("https://github.com/")
        else ""
    )
    parts = [part for part in repo.split("/") if part]
    if len(parts) != 2:
        raise SkillImportError(
            f"The plugin {_text(entry.get('name'))!r} lives outside GitHub; "
            "import it from its repository"
        )
    sha = _text(spec.get("sha")) or _text(spec.get("ref"))
    return GitSource(parts[0], parts[1], ref=sha, path=_text(spec.get("path")))


def _locate(tree: Tree, source: GitSource) -> tuple[str, JsonObject]:
    """Return the plugin folder and its manifest (marketplace entry merged)."""
    folder = source.path
    manifest = _json(tree, _join(folder, MANIFEST))
    if manifest is not None:
        return folder, manifest
    entry = _marketplace_entry(tree, source.skill)
    origin = entry.get("source")
    if not isinstance(origin, str) or not origin.startswith("./"):
        raise _ElsewhereError(_external(entry), entry)
    folder = posixpath.normpath(origin).strip("./").strip("/")
    own = _json(tree, _join(folder, MANIFEST)) or {}
    return folder, {**entry, **own}


def _skills(
    tree: Tree, folder: str, manifest: JsonObject, result: PluginImport, base: str
) -> None:
    for path in _paths(manifest.get("skills"), "skills"):
        for skill_folder in skill_dirs(tree.files, _join(folder, path)):
            url = f"{base}/{quote(skill_folder)}" if base else ""
            result.skills.append(
                folder_skill(tree, skill_folder, source_url=url, notices=result.notices)
            )


def _commands(
    tree: Tree, folder: str, manifest: JsonObject, result: PluginImport
) -> None:
    converted = 0
    for path in _paths(manifest.get("commands"), "commands"):
        prefix = _join(folder, path) + "/"
        for file, (content, _) in sorted(tree.files.items()):
            if not file.startswith(prefix) or not file.endswith(".md"):
                continue
            try:
                text = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
            document = parse_skill_markdown(text)
            name = file[len(prefix) : -len(".md")].replace("/", "-")
            result.skills.append(
                ImportedSkill(
                    name=name,
                    description=document.description,
                    body=document.body or text.strip(),
                    allowed_tools=document.allowed_tools,
                )
            )
            converted += 1
    if converted:
        result.notices.append(
            f"{converted} command(s) became skills; $ARGUMENTS stays plain text"
        )


def _user_config(manifest: JsonObject, result: PluginImport) -> dict[str, bool]:
    """Turn ``userConfig`` into settings; return which keys are sensitive."""
    raw = manifest.get("userConfig")
    options = cast("JsonObject", raw) if isinstance(raw, dict) else {}
    sensitive: dict[str, bool] = {}
    for position, (name, spec_value) in enumerate(options.items()):
        spec = cast("JsonObject", spec_value) if isinstance(spec_value, dict) else {}
        sensitive[name] = bool(spec.get("sensitive"))
        if sensitive[name]:
            continue
        kind = {"number": "number", "boolean": "boolean"}.get(
            _text(spec.get("type")), "text"
        )
        result.settings.append(
            SettingFields(
                key=setting_key(name),
                label=_text(spec.get("title")) or name,
                description=_text(spec.get("description")),
                type=kind,
                required=bool(spec.get("required")),
                default=_default_text(spec.get("default")),
                options=[],
                position=position,
            )
        )
    return sensitive


def _default_text(value: JsonValue) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _converted(value: JsonValue, sensitive: dict[str, bool]) -> JsonValue:
    """Rewrite ``${user_config.KEY}`` in one config value."""
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if sensitive.get(name, False):
                return "${" + re.sub(r"[^A-Z0-9_]", "_", name.upper()) + "}"
            return "{{setting." + setting_key(name) + "}}"

        return _USER_CONFIG_RE.sub(replace, value)
    if isinstance(value, list):
        return [_converted(item, sensitive) for item in cast("list[JsonValue]", value)]
    if isinstance(value, dict):
        return {
            key: _converted(item, sensitive)
            for key, item in cast("JsonObject", value).items()
        }
    return value


def _mcp(
    tree: Tree, folder: str, manifest: JsonObject, sensitive: dict[str, bool]
) -> tuple[JsonObject, list[str]]:
    raw = manifest.get("mcpServers")
    document: JsonObject | None
    if isinstance(raw, dict):
        document = cast("JsonObject", raw)
    elif isinstance(raw, str):
        document = _json(tree, _join(folder, posixpath.normpath(raw).strip("./")))
    else:
        document = _json(tree, _join(folder, ".mcp.json"))
    if not document:
        return {}, []
    servers_raw = document.get("mcpServers", document)
    servers = cast("JsonObject", servers_raw) if isinstance(servers_raw, dict) else {}
    kept: JsonObject = {}
    notices: list[str] = []
    for name, config in servers.items():
        if _PLUGIN_ROOT in json.dumps(config):
            notices.append(
                f"MCP server {name!r} runs files of the plugin itself and was left out"
            )
            continue
        kept[name] = _converted(config, sensitive)
    return ({"mcpServers": kept} if kept else {}), notices


def _bin_setup(tree: Tree, folder: str, result: PluginImport) -> None:
    prefix = _join(folder, "bin") + "/"
    files = {
        path[len(prefix) :]: content
        for path, (content, _) in tree.files.items()
        if path.startswith(prefix) and "/" not in path[len(prefix) :]
    }
    if not files:
        return
    if sum(len(content) for content in files.values()) > MAX_BIN_BYTES:
        result.notices.append("bin/ is too large for a setup script and was left out")
        return
    lines = ["set -eu", 'dest="$HOME/.local/bin"', 'mkdir -p "$dest"']
    for name, content in sorted(files.items()):
        target = f'"$dest"/{shlex.quote(name)}'
        encoded = base64.b64encode(content).decode()
        lines.append(f"echo {shlex.quote(encoded)} | base64 -d > {target}")
        lines.append(f"chmod +x {target}")
    result.setup_script_linux = "\n".join(lines) + "\n"
    result.notices.append(
        "bin/ became a setup script installing its programs into ~/.local/bin"
    )


def import_claude_plugin(text: str) -> PluginImport:
    """Read the Claude Code plugin at a GitHub source into editor values.

    ``owner/repo/name`` picks a plugin of a marketplace repository.
    """
    source = parse_source(text)
    tree = download_repository(GitSource(source.owner, source.repo, ref=source.ref))
    try:
        folder, manifest = _locate(tree, source)
    except _ElsewhereError as elsewhere:
        # One hop: a marketplace entry names the plugin's own repository.
        source = elsewhere.source
        tree = download_repository(GitSource(source.owner, source.repo, ref=source.ref))
        folder, own = _locate(
            tree, GitSource(source.owner, source.repo, path=source.path)
        )
        manifest = {**elsewhere.entry, **own}
    result = PluginImport(
        name=_text(manifest.get("name")) or source.repo,
        description=_text(manifest.get("description")),
        category=_CATEGORIES.get(_text(manifest.get("category")), ""),
        website_url=_https(manifest.get("homepage")),
        repository_url=_https(manifest.get("repository"))
        or f"https://github.com/{source.owner}/{source.repo}",
    )
    base = (
        f"https://github.com/{source.owner}/{source.repo}/tree/{tree.commit}"
        if tree.commit
        else ""
    )
    _skills(tree, folder, manifest, result, base)
    _commands(tree, folder, manifest, result)
    sensitive = _user_config(manifest, result)
    result.mcp_config, notices = _mcp(tree, folder, manifest, sensitive)
    result.notices.extend(notices)
    _bin_setup(tree, folder, result)
    for key, notice in _LEFT_OUT.items():
        if manifest.get(key) or any(
            path.startswith(_join(folder, key) + "/") for path in tree.files
        ):
            result.notices.append(notice)
    if not (result.skills or result.mcp_config):
        raise SkillImportError("The plugin has no skills, commands or MCP servers")
    return result

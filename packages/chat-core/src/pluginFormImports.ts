/**
 * Imports for the plugin editors: SKILL.md files, pasted MCP configurations
 * (the `mcpServers` JSON of Claude, Cursor and VS Code, a command line or a
 * URL), MCP Registry entries, skill folders (GitHub, skills.sh, ZIP) and
 * Claude Code plugins.
 */

import { itemAt } from "./lists";
import { settingToForm } from "./pluginFormPayloads";
import {
  emptyMcpForm,
  emptyRequirementForm,
  emptySetupForm,
  emptyVariableRow,
  joinCommandLine,
  looksSecret,
  newUid,
  setRequirementService,
  splitCommandLine,
  type PluginFormModel,
  type PluginMcpForm,
  type PluginSettingForm,
  type PluginSkillForm,
  type VariableRow,
} from "./pluginForms";
import type {
  CredentialService,
  PluginImport,
  PluginSetting,
  RegistryImport,
  SkillDraft,
} from "./plugins";

/** A SKILL.md split into frontmatter name/description and body. */
export interface SkillDocument {
  name: string;
  description: string;
  body: string;
}

const FRONTMATTER = /^---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/;
const BLOCK_SCALARS = new Set(["|", ">", "|-", ">-", "|+", ">+"]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/** Blank or indented lines continue a block scalar. */
function continuesBlock(line: string): boolean {
  return !line.trim() || /^[ \t]/.test(line);
}

/** The non-blank lines of a block scalar after `index`, and the last line it uses. */
function blockScalar(
  lines: readonly string[],
  index: number,
): { values: string[]; last: number } {
  const values: string[] = [];
  let last = index;
  while (last + 1 < lines.length && continuesBlock(itemAt(lines, last + 1))) {
    last += 1;
    const line = itemAt(lines, last).trim();
    if (line) values.push(line);
  }
  return { values, last };
}

/** Lower-cased frontmatter keys with their (block or quoted) values. */
function frontmatterValues(frontmatter: string): Map<string, string> {
  const values = new Map<string, string>();
  const lines = frontmatter.split(/\r?\n/);
  for (let index = 0; index < lines.length; index += 1) {
    const found = /^([A-Za-z][\w-]*):[ \t]*(.*)$/.exec(itemAt(lines, index));
    if (!found) continue;
    const key = (found[1] ?? "").toLowerCase();
    const raw = (found[2] ?? "").trim();
    if (!BLOCK_SCALARS.has(raw)) {
      values.set(key, raw.replace(/^(["'])(.*)\1$/, "$2").trim());
      continue;
    }
    const block = blockScalar(lines, index);
    index = block.last;
    values.set(key, block.values.join(raw.startsWith("|") ? "\n" : " "));
  }
  return values;
}

/** Parse a SKILL.md (frontmatter optional; mirrors the backend parser). */
export function parseSkillMarkdown(text: string): SkillDocument {
  const match = FRONTMATTER.exec(text);
  if (!match) return { name: "", description: "", body: text.trim() };
  const values = frontmatterValues(match[1] ?? "");
  return {
    name: values.get("name") ?? "",
    description: values.get("description") ?? "",
    body: text.slice(match[0].length).trim(),
  };
}

/**
 * Apply pasted Markdown to a skill: frontmatter fills an empty name or
 * description and is removed from the body.
 */
export function applySkillMarkdown(
  skill: PluginSkillForm,
  text: string,
): PluginSkillForm {
  const parsed = parseSkillMarkdown(text);
  if (!FRONTMATTER.test(text)) return { ...skill, body: text };
  return {
    ...skill,
    name: skill.name.trim() ? skill.name : humanize(parsed.name),
    description: skill.description.trim()
      ? skill.description
      : parsed.description,
    body: parsed.body,
  };
}

function humanize(identifier: string): string {
  const words = identifier.replace(/[-_]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "";
}

const URL_NOISE = new Set(["www", "mcp", "api", "com", "io", "dev", "ai"]);
const PACKAGE_RUNNERS = new Set([
  "npx",
  "uvx",
  "pnpm",
  "bunx",
  "pipx",
  "dlx",
  "run",
  "exec",
]);

/** A server name from a URL's host, or undefined when the text is no URL. */
function urlServerName(text: string): string | undefined {
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return undefined; // Not a URL.
  }
  const parts = url.hostname.split(".").filter((part) => !URL_NOISE.has(part));
  return humanize(parts[0] ?? url.hostname);
}

/** The package or program a command line starts. */
function commandTarget(text: string): string {
  let argv: string[];
  try {
    argv = splitCommandLine(text);
  } catch {
    argv = text.split(/\s+/);
  }
  return (
    argv
      .slice(1)
      .find((arg) => !arg.startsWith("-") && !PACKAGE_RUNNERS.has(arg)) ??
    argv[0] ??
    ""
  );
}

/** A server name from a package name without scope noise or version. */
function packageServerName(target: string): string {
  const withoutVersion = target.replace(/(.)@[^/]*$/, "$1");
  const [scope, pkg] = withoutVersion.startsWith("@")
    ? withoutVersion.slice(1).split("/")
    : ["", withoutVersion.split("/").pop() ?? ""];
  const base = (pkg ?? "")
    .replace(/^(mcp-server-|server-|mcp-)/, "")
    .replace(/(-mcp-server|-mcp|-server)$/, "");
  const chosen = !base || base === "mcp" ? (scope ?? "") : base;
  return humanize(chosen || target);
}

/** A readable server name from a package, URL host or config key. */
function serverNameFrom(source: string): string {
  const text = source.trim();
  return urlServerName(text) ?? packageServerName(commandTarget(text));
}

/** Values a pasted config expects the user to fill in, e.g. `${TOKEN}`. */
const PLACEHOLDER_VALUE = /\$\{[^}]*\}|<[^>]+>|^your[_-]|^x{3,}$|^\.\.\.$/i;

/** A config value as text: objects as JSON, nothing as an empty string. */
function configText(raw: unknown): string {
  if (typeof raw === "string") return raw;
  if (typeof raw === "number" || typeof raw === "boolean") return String(raw);
  return raw === null || raw === undefined ? "" : JSON.stringify(raw);
}

function variablesFromConfig(values: unknown): VariableRow[] {
  if (!isRecord(values)) return [];
  return Object.entries(values).map(([key, raw]) => {
    const value = configText(raw);
    const placeholder = PLACEHOLDER_VALUE.test(value.trim());
    return {
      ...emptyVariableRow(key, placeholder ? "" : value),
      secret: looksSecret(key) || placeholder,
    };
  });
}

function urlServer(
  name: string,
  config: Record<string, unknown>,
  url: string,
): PluginMcpForm {
  const type = configText(config["type"] ?? config["transport"]).toLowerCase();
  const server = emptyMcpForm("url");
  server.name = name ? humanize(name) : serverNameFrom(url);
  server.url = url;
  server.transport =
    type === "sse" || /\/sse\/?$/.test(url) ? "sse" : "streamable_http";
  server.variables = variablesFromConfig(
    config["headers"] ?? config["http_headers"],
  );
  return server;
}

function commandServer(
  name: string,
  config: Record<string, unknown>,
): PluginMcpForm {
  const command = config["command"];
  const program = typeof command === "string" ? command : "";
  const rawArgs = config["args"];
  const args = Array.isArray(rawArgs) ? rawArgs.map(String) : [];
  const server = emptyMcpForm("command");
  server.commandLine = args.length
    ? joinCommandLine([program, ...args])
    : program;
  server.name = name ? humanize(name) : "";
  server.variables = variablesFromConfig(config["env"]);
  if (!server.name) server.name = serverNameFrom(server.commandLine);
  return server;
}

function serverFromConfig(
  name: string,
  config: Record<string, unknown>,
): PluginMcpForm {
  const url = config["url"];
  return typeof url === "string" && url
    ? urlServer(name, config, url)
    : commandServer(name, config);
}

/** Result of reading a pasted MCP configuration. */
export interface McpImport {
  servers: PluginMcpForm[];
  error?: string;
}

function isServer(value: Record<string, unknown>): boolean {
  return "command" in value || "url" in value;
}

/** Named server configs of pasted JSON (one unnamed server for a bare config). */
function jsonServers(data: unknown): [string, Record<string, unknown>][] {
  const record: Record<string, unknown> = isRecord(data) ? data : {};
  if (isServer(record)) return [["", record]];
  const map =
    record["mcpServers"] ??
    record["servers"] ??
    record["mcp_servers"] ??
    record;
  return Object.entries(isRecord(map) ? map : {}).flatMap<
    [string, Record<string, unknown>]
  >(([name, value]) =>
    isRecord(value) && isServer(value) ? [[name, value]] : [],
  );
}

function parseMcpJson(source: string): McpImport {
  let data: unknown;
  try {
    data = JSON.parse(source);
  } catch {
    return { servers: [], error: "This is not valid JSON." };
  }
  const entries = jsonServers(data);
  if (!entries.length)
    return {
      servers: [],
      error: "No MCP server found. Expected `command` or `url` entries.",
    };
  return {
    servers: entries.map(([name, value]) => serverFromConfig(name, value)),
  };
}

function parseCommandLine(source: string): McpImport {
  const line = source.replace(/^(claude|codex)\s+mcp\s+add\b.*?\s--\s+/, "");
  try {
    splitCommandLine(line);
  } catch (cause) {
    return {
      servers: [],
      error: cause instanceof Error ? cause.message : String(cause),
    };
  }
  const server = emptyMcpForm("command");
  server.commandLine = line;
  server.name = serverNameFrom(line);
  return { servers: [server] };
}

/**
 * Read MCP servers from pasted text: `{"mcpServers": {...}}` (Claude,
 * Cursor), `{"servers": {...}}` (VS Code), a map of named servers, a single
 * server object, a URL or a command line such as `npx -y <package>`.
 */
export function parseMcpConfig(text: string): McpImport {
  const source = text.trim();
  if (!source) return { servers: [], error: "Paste a configuration first." };
  if (source.startsWith("{") || source.startsWith("["))
    return parseMcpJson(source);
  if (/^https?:\/\//i.test(source))
    return { servers: [serverFromConfig("", { url: source })] };
  return parseCommandLine(source);
}

/** A form filled from a registry entry, and what the user still has to do. */
export interface RegistryFormImport {
  form: PluginFormModel;
  /** Servers the import added (to show expanded). */
  servers: PluginMcpForm[];
  /** The remote signs in with OAuth but no matching OAuth service exists. */
  oauthUnavailable: boolean;
}

/**
 * Fill a plugin form from an MCP Registry entry: an empty name and
 * description, its server (added to the others) and where it came from.
 * An OAuth remote signs in through the matching MCP OAuth service, when one
 * exists among `services`.
 */
export function applyRegistryImport(
  form: PluginFormModel,
  imported: RegistryImport,
  services: readonly CredentialService[],
): RegistryFormImport {
  const { servers } = parseMcpConfig(JSON.stringify(imported.mcp_config));
  let next: PluginFormModel = {
    ...form,
    name: form.name.trim() ? form.name : imported.name,
    description: form.description.trim()
      ? form.description
      : imported.description,
    mcps: [...form.mcps, ...servers],
    settings: mergeSettings(form.settings, imported.settings),
    source: {
      icon: imported.icon ?? null,
      registryName: imported.registry_name,
      registryVersion: imported.registry_version,
      websiteUrl: imported.website_url,
      repositoryUrl: imported.repository_url,
    },
  };
  const service = services.find(
    (item) => item.id === imported.oauth_service_id,
  );
  const [server] = servers;
  if (imported.auth !== "oauth" || !server) {
    return { form: next, servers, oauthUnavailable: false };
  }
  if (!service) return { form: next, servers, oauthUnavailable: true };
  const requirement = emptyRequirementForm();
  next = {
    ...next,
    requirements: [...next.requirements, requirement],
    mcps: next.mcps.map((mcp) =>
      mcp.uid === server.uid ? { ...mcp, authType: "oauth" } : mcp,
    ),
  };
  return {
    form: setRequirementService(next, requirement.uid, service),
    servers,
    oauthUnavailable: false,
  };
}

/** Adds imported settings whose keys the form does not have yet. */
function mergeSettings(
  current: PluginSettingForm[] | undefined,
  imported: readonly PluginSetting[],
): PluginSettingForm[] {
  const rows = [...(current ?? [])];
  const keys = new Set(rows.map((row) => row.key));
  for (const setting of imported) {
    if (keys.has(setting.key)) continue;
    keys.add(setting.key);
    rows.push(settingToForm(setting));
  }
  return rows;
}

/** An imported skill as an editor row (its files already stored). */
function skillDraftToForm(draft: SkillDraft): PluginSkillForm {
  return {
    uid: newUid("skill"),
    name: draft.name,
    description: draft.description,
    body: draft.body,
    files: [...draft.files],
    meta: {
      license: draft.license,
      compatibility: draft.compatibility,
      metadata: { ...draft.metadata },
      allowedTools: draft.allowed_tools,
      sourceUrl: draft.source_url,
    },
  };
}

/**
 * Adds imported skills; a skill with the name of an existing one replaces
 * its content but keeps its id (chat selections stay valid).
 */
export function mergeSkillDrafts(
  current: readonly PluginSkillForm[],
  drafts: readonly SkillDraft[],
): PluginSkillForm[] {
  const skills = [...current];
  for (const draft of drafts) {
    const row = skillDraftToForm(draft);
    const index = skills.findIndex(
      (skill) => skill.name.trim().toLowerCase() === draft.name.toLowerCase(),
    );
    const id = index >= 0 ? itemAt(skills, index).id : undefined;
    if (index < 0) skills.push(row);
    else skills[index] = id ? { ...row, id } : row;
  }
  return skills;
}

/** Text the user left empty takes the imported one. */
function orImported<T extends string>(current: T | undefined, imported: T): T {
  return current?.trim() ? current : imported;
}

/** Links of an imported plugin; a registry entry and icon stay as they were. */
function importedSource(
  source: PluginFormModel["source"],
  imported: PluginImport,
): NonNullable<PluginFormModel["source"]> {
  return {
    icon: source?.icon ?? null,
    registryName: source?.registryName ?? "",
    registryVersion: source?.registryVersion ?? "",
    websiteUrl: imported.website_url,
    repositoryUrl: imported.repository_url,
  };
}

/**
 * Fills the editor from a Claude Code plugin: empty name and description,
 * category, skills, settings, MCP servers and an empty setup script.
 */
export function applyPluginImport(
  form: PluginFormModel,
  imported: PluginImport,
): PluginFormModel {
  const { servers } = parseMcpConfig(JSON.stringify(imported.mcp_config));
  const setup = form.setup ?? emptySetupForm();
  return {
    ...form,
    skills: mergeSkillDrafts(form.skills, imported.skills),
    name: orImported(form.name, imported.name),
    description: orImported(form.description, imported.description),
    category: orImported(form.category, imported.category),
    mcps: [...form.mcps, ...servers],
    settings: mergeSettings(form.settings, imported.settings),
    setup: {
      ...setup,
      linux: orImported(setup.linux, imported.setup_script_linux),
    },
    source: importedSource(form.source, imported),
  };
}

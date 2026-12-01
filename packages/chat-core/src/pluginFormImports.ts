/**
 * Imports for the plugin editors: SKILL.md files and pasted MCP
 * configurations (the `mcpServers` JSON of Claude, Cursor and VS Code, a
 * command line or a URL).
 */

import {
  emptyMcpForm,
  emptyVariableRow,
  joinCommandLine,
  looksSecret,
  splitCommandLine,
  type PluginMcpForm,
  type PluginSkillForm,
  type VariableRow,
} from "./pluginForms";

/** A SKILL.md split into frontmatter name/description and body. */
export interface SkillDocument {
  name: string;
  description: string;
  body: string;
}

const FRONTMATTER = /^---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/;

/** Parse a SKILL.md (frontmatter optional; mirrors the backend parser). */
export function parseSkillMarkdown(text: string): SkillDocument {
  const match = FRONTMATTER.exec(text ?? "");
  if (!match) return { name: "", description: "", body: (text ?? "").trim() };
  const values: Record<string, string> = {};
  const lines = match[1]!.split(/\r?\n/);
  for (let index = 0; index < lines.length; index += 1) {
    const found = /^([A-Za-z][\w-]*):[ \t]*(.*)$/.exec(lines[index]!);
    if (!found) continue;
    const key = found[1]!.toLowerCase();
    const raw = found[2]!.trim();
    if (["|", ">", "|-", ">-", "|+", ">+"].includes(raw)) {
      const block: string[] = [];
      while (
        index + 1 < lines.length &&
        (!lines[index + 1]!.trim() || /^[ \t]/.test(lines[index + 1]!))
      ) {
        index += 1;
        if (lines[index]!.trim()) block.push(lines[index]!.trim());
      }
      values[key] = block.join(raw.startsWith("|") ? "\n" : " ");
    } else {
      values[key] = raw.replace(/^(["'])(.*)\1$/, "$2").trim();
    }
  }
  return {
    name: values.name ?? "",
    description: values.description ?? "",
    body: (text ?? "").slice(match[0].length).trim(),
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
  if (!FRONTMATTER.test(text ?? "")) return { ...skill, body: text };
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

/** A readable server name from a package, URL host or config key. */
export function serverNameFrom(source: string): string {
  const text = source.trim();
  try {
    const url = new URL(text);
    const parts = url.hostname
      .split(".")
      .filter(
        (part) =>
          !["www", "mcp", "api", "com", "io", "dev", "ai"].includes(part),
      );
    return humanize(parts[0] ?? url.hostname);
  } catch {
    // Not a URL.
  }
  let argv: string[] = [];
  try {
    argv = splitCommandLine(text);
  } catch {
    argv = text.split(/\s+/);
  }
  const runners = new Set([
    "npx",
    "uvx",
    "pnpm",
    "bunx",
    "pipx",
    "dlx",
    "run",
    "exec",
  ]);
  const target =
    argv.slice(1).find((arg) => !arg.startsWith("-") && !runners.has(arg)) ??
    argv[0] ??
    "";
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

/** Values a pasted config expects the user to fill in, e.g. `${TOKEN}`. */
const PLACEHOLDER_VALUE = /\$\{[^}]*\}|<[^>]+>|^your[_-]|^x{3,}$|^\.\.\.$/i;

function variablesFromConfig(values: unknown): VariableRow[] {
  if (!values || typeof values !== "object") return [];
  return Object.entries(values as Record<string, unknown>).map(([key, raw]) => {
    const value = typeof raw === "string" ? raw : String(raw ?? "");
    const placeholder = PLACEHOLDER_VALUE.test(value.trim());
    return {
      ...emptyVariableRow(key, placeholder ? "" : value),
      secret: looksSecret(key) || placeholder,
    };
  });
}

function serverFromConfig(
  name: string,
  config: Record<string, unknown>,
): PluginMcpForm {
  const type = String(config.type ?? config.transport ?? "").toLowerCase();
  const url = typeof config.url === "string" ? config.url : "";
  const server = emptyMcpForm(url ? "url" : "command");
  server.name = name ? humanize(name) : "";
  if (url) {
    server.url = url;
    server.transport =
      type === "sse" || /\/sse\/?$/.test(url) ? "sse" : "streamable_http";
    server.variables = variablesFromConfig(
      config.headers ?? config.http_headers,
    );
    if (!server.name) server.name = serverNameFrom(url);
    return server;
  }
  const command = typeof config.command === "string" ? config.command : "";
  const args = Array.isArray(config.args) ? config.args.map(String) : [];
  server.commandLine = args.length
    ? joinCommandLine([command, ...args])
    : command;
  server.variables = variablesFromConfig(config.env);
  if (!server.name) server.name = serverNameFrom(server.commandLine);
  return server;
}

/** Result of reading a pasted MCP configuration. */
export interface McpImport {
  servers: PluginMcpForm[];
  error?: string;
}

/**
 * Read MCP servers from pasted text: `{"mcpServers": {...}}` (Claude,
 * Cursor), `{"servers": {...}}` (VS Code), a map of named servers, a single
 * server object, a URL or a command line such as `npx -y <package>`.
 */
export function parseMcpConfig(text: string): McpImport {
  const source = (text ?? "").trim();
  if (!source) return { servers: [], error: "Paste a configuration first." };
  if (source.startsWith("{") || source.startsWith("[")) {
    let data: unknown;
    try {
      data = JSON.parse(source);
    } catch {
      return { servers: [], error: "This is not valid JSON." };
    }
    const record = (data && typeof data === "object" ? data : {}) as Record<
      string,
      unknown
    >;
    const isServer = (value: unknown) =>
      !!value &&
      typeof value === "object" &&
      ("command" in (value as object) || "url" in (value as object));
    let entries: Array<[string, unknown]>;
    if (isServer(record)) entries = [["", record]];
    else {
      const map = (record.mcpServers ??
        record.servers ??
        record.mcp_servers ??
        record) as Record<string, unknown>;
      entries = Object.entries(map ?? {}).filter(([, value]) =>
        isServer(value),
      );
    }
    if (!entries.length)
      return {
        servers: [],
        error: "No MCP server found. Expected `command` or `url` entries.",
      };
    return {
      servers: entries.map(([name, value]) =>
        serverFromConfig(name, value as Record<string, unknown>),
      ),
    };
  }
  if (/^https?:\/\//i.test(source)) {
    return { servers: [serverFromConfig("", { url: source })] };
  }
  const line = source.replace(/^(claude|codex)\s+mcp\s+add\b.*?\s--\s+/, "");
  try {
    splitCommandLine(line);
  } catch (cause) {
    return { servers: [], error: (cause as Error).message };
  }
  const server = emptyMcpForm("command");
  server.commandLine = line;
  server.name = serverNameFrom(line);
  return { servers: [server] };
}

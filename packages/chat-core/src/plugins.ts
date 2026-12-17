/**
 * Plugin catalog types shared by the web and native clients. A plugin
 * bundles skills (Markdown instructions agents load on demand) and MCP
 * servers (tools), plus the credentials they need. Plugins are personal,
 * shared with the organization, or integrations OpenCuria curates from the
 * MCP Registry. Core capabilities (Computer Use, Apps) are no plugins to
 * choose: admins switch them off per organization.
 */

import type { components } from "./generated/openapi";

type Schemas = components["schemas"];

export type PluginCredentialServiceType = Schemas["CredentialType"];
export type PluginMcpAuthType = Schemas["PluginMcpServerOut"]["auth_type"];
/** Who owns a plugin: the user, the organization or OpenCuria. */
export type PluginScope = Schemas["PluginOut"]["scope"];
/** Where a listed plugin comes from: OpenCuria's catalog, the organization or the user. */
export type PluginOrigin = Schemas["PluginOut"]["origin"];

export type PluginSkillIn = Schemas["PluginSkillIn"];

export type PluginMcpToolPolicy = Schemas["McpToolPolicy"];

export type PluginMcpServer = Schemas["PluginMcpServerOut"];

export type PluginMcpServerIn = Schemas["PluginMcpServerIn"];

/**
 * A credential service the plugin needs (by `service_id`, or a
 * `new_service` created with it), optionally with the credential it always
 * uses (`credential_id`) or a `value` stored as that credential. Without
 * one, each workspace attaches its own credential of the service.
 */
export type PluginCredentialRequirementIn =
  Schemas["PluginCredentialRequirementIn"];

export type PluginCredentialRequirement =
  Schemas["PluginCredentialRequirementOut"];

export type Plugin = Schemas["PluginOut"];

export type PluginCreateIn = Schemas["PluginCreateIn"];

/** Lists that are sent replace the stored lists; omitted lists are kept. */
export type PluginUpdateIn = Schemas["PluginUpdateIn"];

/** A service a credential belongs to (env var, file, SSH key or MCP OAuth). */
export type CredentialService = Schemas["CredentialServiceWithActivationOut"];

/** A skill the user can select for a chat or scheduled task. */
export type SelectableSkill = Schemas["SkillOut"];

/** A core capability and whether the organization keeps it on (admins). */
export type CorePlugin = Schemas["CorePluginOut"];

/** An MCP Registry search result (third-party, not reviewed). */
export type RegistryServer = Schemas["RegistryServerOut"];

/** Plugin editor values from a registry entry; nothing is saved yet. */
export type RegistryImport = Schemas["RegistryImportOut"];

const BOUND_PLACEHOLDER = /^\{\{\s*credential\.([A-Za-z0-9_.-]{1,128})\s*\}\}$/;

/** Requirement key of a value that is exactly `{{credential.KEY}}`, else `null`. */
export function boundCredentialKey(value: string): string | null {
  return BOUND_PLACEHOLDER.exec(value)?.[1] ?? null;
}

/** Variables (stdio) or headers (URL) of a server with what they hold. */
export function serverVariableList(
  server: Pick<PluginMcpServer, "transport" | "env" | "headers">,
): { name: string; secret: boolean }[] {
  const mapping = server.transport === "stdio" ? server.env : server.headers;
  return Object.entries(mapping).map(([name, value]) => ({
    name,
    secret: boundCredentialKey(value) !== null,
  }));
}

/** "Uses “Work token”" or "Each workspace adds its own". */
export function credentialSourceLabel(
  requirement: Pick<
    PluginCredentialRequirement,
    "credential_id" | "credential_name"
  >,
): string {
  return requirement.credential_id
    ? `Uses “${requirement.credential_name}”`
    : "Each workspace adds its own";
}

/** "Integration", "Organization" or "Personal". */
export function pluginOriginLabel(origin: PluginOrigin): string {
  if (origin === "catalog" || origin === "core") return "Integration";
  return origin === "organization" ? "Organization" : "Personal";
}

/** Section order of the plugin catalog: integrations, then own plugins. */
export const PLUGIN_ORIGINS: PluginOrigin[] = [
  "catalog",
  "personal",
  "organization",
];

/** Plugins of one origin, by name. */
export function pluginsOfOrigin<P extends Pick<Plugin, "origin" | "name">>(
  plugins: P[],
  origin: PluginOrigin,
): P[] {
  return plugins
    .filter((plugin) => plugin.origin === origin)
    .sort((a, b) => a.name.localeCompare(b.name));
}

/** The letter a plugin without an icon shows. */
export function pluginInitial(name: string): string {
  for (const char of name) {
    if (/\d/.test(char) || char.toLowerCase() !== char.toUpperCase())
      return char.toUpperCase();
  }
  return "?";
}

/** "From the MCP Registry: app.linear/linear 1.0.2" for plugins made from it. */
export function registrySourceLabel(
  plugin: Pick<Plugin, "registry_name" | "registry_version">,
): string {
  if (!plugin.registry_name) return "";
  const version = plugin.registry_version ? ` ${plugin.registry_version}` : "";
  return `From the MCP Registry: ${plugin.registry_name}${version}`;
}

/** "1 skill · 2 MCP servers"; empty parts are left out. */
export function pluginContents(
  plugin: Pick<Plugin, "skills" | "mcp_servers">,
): string {
  const skills = plugin.skills.length;
  const servers = plugin.mcp_servers.length;
  return [
    skills ? `${String(skills)} ${skills === 1 ? "skill" : "skills"}` : "",
    servers
      ? `${String(servers)} ${servers === 1 ? "MCP server" : "MCP servers"}`
      : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/**
 * Availability for admins: "Unpublished", "Available" (released for the
 * organization) or "Not released". Personal plugins are always "Available".
 */
export function pluginAvailability(
  plugin: Pick<Plugin, "enabled" | "published" | "org_enabled"> & {
    scope?: PluginScope;
  },
): "Unpublished" | "Available" | "Not released" {
  if (plugin.scope === "personal") return "Available";
  if (!plugin.enabled || !plugin.published) return "Unpublished";
  return plugin.org_enabled ? "Available" : "Not released";
}

/** Releasing requires a published, enabled plugin; withdrawing always works. */
export function canTogglePlugin(
  plugin: Pick<Plugin, "enabled" | "published" | "org_enabled"> & {
    scope?: PluginScope;
  },
): boolean {
  if (plugin.scope === "personal") return false;
  return plugin.org_enabled || (plugin.enabled && plugin.published);
}

const SAFE_ARG = /^[A-Za-z0-9_@%+=:,./-]+$/;

/** Shell-quote one argument for display (`'a b'`, `''`). */
export function quoteArgument(arg: string): string {
  if (arg && SAFE_ARG.test(arg)) return arg;
  return `'${arg.replace(/'/g, `'"'"'`)}'`;
}

/** The command line of a stdio server, otherwise its URL. */
export function mcpEndpoint(
  server: Pick<PluginMcpServer, "transport" | "command" | "args" | "url">,
): string {
  return server.transport === "stdio"
    ? [server.command, ...server.args.map(quoteArgument)]
        .filter(Boolean)
        .join(" ")
    : server.url;
}

/** "Command", "Streamable HTTP", "SSE" or "Built-in". */
export function mcpTransportLabel(transport: string): string {
  switch (transport) {
    case "builtin":
      return "Built-in";
    case "streamable_http":
      return "Streamable HTTP";
    case "stdio":
      return "Command";
    default:
      return transport.toUpperCase();
  }
}

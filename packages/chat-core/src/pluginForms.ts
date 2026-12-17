/**
 * Form model and edits for the plugin editors of the web and native clients.
 *
 * Keeps the editors thin: editable rows for skills, MCP servers, variables
 * and credential requirements, plus edits that keep dependent fields
 * consistent. Edits never mutate their input; they return the next form.
 * API conversion lives in `pluginFormPayloads`, pasted imports in
 * `pluginFormImports`, client-side checks in `pluginFormValidation`.
 *
 * Slugs are never user-editable: payloads send empty slugs and the
 * backend derives them from the names. Timeouts are not configurable.
 */

import type {
  CredentialService,
  PluginCategory,
  PluginCredentialServiceType,
  PluginMcpAuthType,
  PluginMcpToolPolicy,
  PluginSettingType,
  PluginSkillFile,
} from "./plugins";
import { quoteArgument } from "./plugins";

/** Exact placeholder syntax for per-user credentials in values. */
export const PLACEHOLDER_EXAMPLE = "{{credential.KEY}}";

/** How an MCP server is reached: a command in the workspace or a URL. */
export type McpKind = "command" | "url";
export type McpUrlTransport = "streamable_http" | "sse";
export type PluginServiceTypeOption = PluginCredentialServiceType;

/**
 * Where a secret variable gets its value: a value stored as a credential
 * the plugin uses, an existing credential, or each workspace's own.
 */
export type SecretSource = "value" | "credential" | "per_user";

/**
 * One environment variable (command) or header (URL). A secret variable is
 * a credential requirement of the plugin: its value lives in a credential,
 * never in the plugin.
 */
export interface VariableRow {
  uid: string;
  key: string;
  /** The plain value, or a new secret value to store as a credential. */
  value: string;
  secret: boolean;
  source: SecretSource;
  /** The credential the plugin uses (its saved value for source "value"). */
  credentialId: string;
  credentialName: string;
  /** Credential service of the secret; empty creates a new one on save. */
  serviceId: string;
  /** The requirement key the variable is bound to (kept across edits). */
  requirementKey: string;
  /** Kept from the stored requirement: optional secrets and their purpose. */
  required: boolean;
  description: string;
}

/** Frontmatter fields of a skill beyond name and description, kept as loaded. */
interface PluginSkillMeta {
  license: string;
  compatibility: string;
  metadata: Record<string, string>;
  allowedTools: string;
  sourceUrl: string;
}

export interface PluginSkillForm {
  uid: string;
  id?: string;
  name: string;
  description: string;
  body: string;
  /**
   * The supporting files of the skill folder (stored by hash). Undefined
   * keeps what the stored skill has; a list replaces it.
   */
  files?: PluginSkillFile[];
  /** Undefined keeps what the stored skill has. */
  meta?: PluginSkillMeta;
}

/** A typed, non-secret setting asked for when the plugin is enabled. */
export interface PluginSettingForm {
  uid: string;
  key: string;
  label: string;
  description: string;
  type: PluginSettingType;
  required: boolean;
  defaultValue: string;
  /** Choices of a select setting. */
  options: string[];
}

/** The software a plugin installs into workspaces, once per version. */
export interface PluginSetupForm {
  linux: string;
  windows: string;
  timeoutSeconds: number;
}

/** The default time limit of a setup run. */
const DEFAULT_SETUP_TIMEOUT_SECONDS = 900;

export interface PluginMcpForm {
  uid: string;
  id?: string;
  name: string;
  kind: McpKind;
  commandLine: string;
  url: string;
  transport: McpUrlTransport;
  /** Environment variables (command) or headers (URL). */
  variables: VariableRow[];
  authType: PluginMcpAuthType;
  oauthRequirementKey: string;
  /** Kept as loaded; not edited in the clients. */
  cwd: string;
  desktop: "none" | "server_start" | "first_tool";
  toolPolicy?: PluginMcpToolPolicy;
  runtimeArtifact?: { id: string; version: string } | null;
}

/** A credential requirement not bound to a variable (e.g. OAuth). */
export interface PluginRequirementForm {
  uid: string;
  reqKey: string;
  description: string;
  required: boolean;
  serviceId: string;
  credentialType: PluginServiceTypeOption;
  /** The credential the plugin uses; empty: each workspace attaches one. */
  credentialId: string;
}

/**
 * The MCP Registry entry a plugin was made from, with its stored icon (a
 * content hash) and links; sent with the plugin when set.
 */
interface PluginFormSource {
  icon: string | null;
  registryName: string;
  registryVersion: string;
  websiteUrl: string;
  repositoryUrl: string;
}

export interface PluginFormModel {
  name: string;
  description: string;
  /** Only used when creating; organization plugins need an admin. */
  scope: "personal" | "organization";
  skills: PluginSkillForm[];
  mcps: PluginMcpForm[];
  requirements: PluginRequirementForm[];
  availableServices?: CredentialService[] | undefined;
  /** Set by a registry import; kept as stored otherwise. */
  source?: PluginFormSource | undefined;
  /** Section of the plugin lists; undefined keeps the stored one. */
  category?: PluginCategory | undefined;
  /** Undefined keeps the stored settings. */
  settings?: PluginSettingForm[] | undefined;
  /** Undefined keeps the stored setup. */
  setup?: PluginSetupForm | undefined;
}

let uidCounter = 0;

/** Unique row key for list rendering (never sent to the backend). */
export function newUid(prefix = "row"): string {
  uidCounter += 1;
  return `${prefix}-${Date.now().toString(36)}-${String(uidCounter)}`;
}

/** URL-safe slug derivation (mirrors backend `slugify` behavior loosely). */
export function slugify(value: string): string {
  return value
    .toLowerCase()
    .trim()
    .replace(/[^\w\s-]/g, "")
    .replace(/[\s_]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
}

const SECRET_NAME = /(key|token|secret|password|passwd|auth|bearer|cookie)/i;

/** Whether a variable name usually holds a secret (`GITHUB_TOKEN`). */
export function looksSecret(name: string): boolean {
  return SECRET_NAME.test(name);
}

export function emptyVariableRow(key = "", value = ""): VariableRow {
  return {
    uid: newUid("var"),
    key,
    value,
    secret: looksSecret(key),
    source: "value",
    credentialId: "",
    credentialName: "",
    serviceId: "",
    requirementKey: "",
    required: true,
    description: "",
  };
}

/**
 * A secret with a saved value: leaving the value empty keeps it; a new
 * value is stored as a new credential, the saved one stays.
 */
export function isSavedSecret(row: VariableRow): boolean {
  return row.secret && row.source === "value" && !!row.credentialId;
}

/** Requirement key of a secret variable: `GITHUB_TOKEN` -> `github_token`. */
export function secretKey(name: string): string {
  const key = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^[_-]+|[_-]+$/g, "");
  return key || "secret";
}

export function emptySkillForm(): PluginSkillForm {
  return { uid: newUid("skill"), name: "", description: "", body: "" };
}

export function emptySettingForm(): PluginSettingForm {
  return {
    uid: newUid("setting"),
    key: "",
    label: "",
    description: "",
    type: "text",
    required: false,
    defaultValue: "",
    options: [],
  };
}

export function emptySetupForm(): PluginSetupForm {
  return {
    linux: "",
    windows: "",
    timeoutSeconds: DEFAULT_SETUP_TIMEOUT_SECONDS,
  };
}

export function emptyMcpForm(kind: McpKind = "command"): PluginMcpForm {
  return {
    uid: newUid("mcp"),
    name: "",
    kind,
    commandLine: "",
    url: "",
    transport: "streamable_http",
    variables: [],
    authType: "none",
    oauthRequirementKey: "",
    cwd: "/workspace",
    desktop: "none",
  };
}

export function emptyRequirementForm(): PluginRequirementForm {
  return {
    uid: newUid("req"),
    reqKey: "",
    description: "",
    required: true,
    serviceId: "",
    credentialType: "env",
    credentialId: "",
  };
}

export function emptyPluginForm(
  scope: PluginFormModel["scope"] = "personal",
): PluginFormModel {
  return {
    name: "",
    description: "",
    scope,
    skills: [],
    mcps: [],
    requirements: [],
    source: undefined,
    category: "",
    settings: [],
    setup: emptySetupForm(),
  };
}

/** Credential type of a requirement form for a service's credential type. */
export function toServiceType(value: string): PluginServiceTypeOption {
  if (value === "file" || value === "ssh_key" || value === "mcp_oauth")
    return value;
  return "env";
}

// ---------------------------------------------------------------------------
// Command lines
// ---------------------------------------------------------------------------

/**
 * Split a command line like a POSIX shell would, without expansion:
 * whitespace separates words, quotes group them, backslash escapes.
 *
 * @throws Error on an unterminated quote.
 */
export function splitCommandLine(text: string): string[] {
  return new CommandLineSplitter(text).split();
}

/** The shell word splitter behind `splitCommandLine`, one character at a time. */
class CommandLineSplitter {
  private readonly words: string[] = [];
  private current = "";
  private inWord = false;
  private quote: "'" | '"' | null = null;
  private index = 0;

  constructor(private readonly text: string) {}

  split(): string[] {
    for (; this.index < this.text.length; this.index += 1)
      this.step(this.text.charAt(this.index));
    if (this.quote) throw new Error("Unterminated quote in the command line.");
    if (this.inWord) this.words.push(this.current);
    return this.words;
  }

  private step(char: string): void {
    if (this.quote === "'") this.singleQuoted(char);
    else if (this.quote === '"') this.doubleQuoted(char);
    else this.unquoted(char);
  }

  /** The character after the current one ("" at the end). */
  private next(): string {
    return this.text.charAt(this.index + 1);
  }

  /** Take the next character literally and skip it. */
  private takeNext(): void {
    this.current += this.next();
    this.index += 1;
  }

  private singleQuoted(char: string): void {
    if (char === "'") this.quote = null;
    else this.current += char;
  }

  /** Inside double quotes a backslash escapes only `"`, `\`, `$` and a backtick. */
  private doubleQuoted(char: string): void {
    if (char === '"') this.quote = null;
    else if (char === "\\" && /["\\$`]/.test(this.next())) this.takeNext();
    else this.current += char;
  }

  private unquoted(char: string): void {
    if (char === "'" || char === '"') {
      this.quote = char;
      this.inWord = true;
    } else if (char === "\\") {
      if (this.index + 1 < this.text.length) this.takeNext();
      this.inWord = true;
    } else if (/\s/.test(char)) {
      if (this.inWord) this.words.push(this.current);
      this.current = "";
      this.inWord = false;
    } else {
      this.current += char;
      this.inWord = true;
    }
  }
}

/** Join executable and arguments into a copyable command line. */
export function joinCommandLine(argv: string[]): string {
  return argv.map(quoteArgument).join(" ");
}

/**
 * Drops credential choices the plugin may not use, e.g. personal credentials
 * after switching a new plugin to the organization. Such secrets go back to
 * "Enter a value"; other credentials go back to "each workspace adds its own".
 */
export function keepUsableCredentials(
  form: PluginFormModel,
  usable: (credentialId: string) => boolean,
): PluginFormModel {
  const allowed = (id: string) => !id || usable(id);
  return {
    ...form,
    mcps: form.mcps.map((mcp) => ({
      ...mcp,
      variables: mcp.variables.map((row) =>
        allowed(row.credentialId)
          ? row
          : {
              ...row,
              source: "value",
              value: "",
              credentialId: "",
              credentialName: "",
              serviceId: "",
            },
      ),
    })),
    requirements: form.requirements.map((requirement) =>
      allowed(requirement.credentialId)
        ? requirement
        : { ...requirement, credentialId: "" },
    ),
  };
}

interface PluginFormEntries {
  skills: PluginSkillForm;
  mcps: PluginMcpForm;
  requirements: PluginRequirementForm;
  settings: PluginSettingForm;
}

/** Replaces one skill, MCP server or requirement, found by its uid. */
export function updateEntry<K extends keyof PluginFormEntries>(
  form: PluginFormModel,
  list: K,
  uid: string,
  update: (entry: PluginFormEntries[K]) => PluginFormEntries[K],
): PluginFormModel {
  const entries = (form[list] ?? []) as PluginFormEntries[K][];
  return {
    ...form,
    [list]: entries.map((entry) => (entry.uid === uid ? update(entry) : entry)),
  };
}

/** Removes one skill, MCP server or requirement. */
export function removeEntry(
  form: PluginFormModel,
  list: keyof PluginFormEntries,
  uid: string,
): PluginFormModel {
  const entries = (form[list] ?? []) as { uid: string }[];
  return { ...form, [list]: entries.filter((entry) => entry.uid !== uid) };
}

/**
 * Switches an MCP server between command and URL and clears what the new
 * kind does not use, so no stale value hides in the payload.
 */
export function setMcpKind(
  form: PluginFormModel,
  uid: string,
  kind: McpKind,
): PluginFormModel {
  return updateEntry(form, "mcps", uid, (mcp) => {
    if (mcp.kind === kind) return mcp;
    return kind === "command"
      ? {
          ...mcp,
          kind,
          url: "",
          variables: [],
          authType: "none",
          oauthRequirementKey: "",
        }
      : { ...mcp, kind, desktop: "none", commandLine: "", variables: [] };
  });
}

/** Turns MCP OAuth on or off; off forgets the requirement. */
export function setMcpAuthentication(
  form: PluginFormModel,
  uid: string,
  authType: PluginMcpAuthType,
): PluginFormModel {
  return updateEntry(form, "mcps", uid, (mcp) => ({
    ...mcp,
    authType,
    oauthRequirementKey: authType === "none" ? "" : mcp.oauthRequirementKey,
  }));
}

/**
 * Links an OAuth MCP server to a requirement; the server then uses the
 * endpoint of the requirement's OAuth service, which must match exactly.
 */
export function setMcpOAuthRequirement(
  form: PluginFormModel,
  uid: string,
  requirementKey: string,
  services: CredentialService[],
): PluginFormModel {
  const requirement = form.requirements.find(
    (entry) => entry.reqKey === requirementKey,
  );
  const service = services.find((entry) => entry.id === requirement?.serviceId);
  return updateEntry(form, "mcps", uid, (mcp) => ({
    ...mcp,
    oauthRequirementKey: requirementKey,
    url:
      service?.credential_type === "mcp_oauth"
        ? service.oauth_server_url
        : mcp.url,
  }));
}

/** `api_key` from "API Key": the default requirement key for a service. */
function requirementKeyFor(serviceName: string): string {
  return slugify(serviceName).replace(/-/g, "_");
}

/**
 * Points a requirement at a credential service: takes over its type, fills
 * an empty key from the service name and, for MCP OAuth, links the OAuth
 * server (the only one, if none is linked yet) to the service's endpoint.
 */
export function setRequirementService(
  form: PluginFormModel,
  uid: string,
  service: CredentialService,
): PluginFormModel {
  const current = form.requirements.find((entry) => entry.uid === uid);
  if (!current) return form;
  const reqKey = current.reqKey.trim()
    ? current.reqKey
    : requirementKeyFor(service.name);
  const next = updateEntry(form, "requirements", uid, (entry) => ({
    ...entry,
    serviceId: service.id,
    credentialType: toServiceType(service.credential_type),
    reqKey,
  }));
  if (service.credential_type !== "mcp_oauth") return next;
  let linked = next.mcps.filter((mcp) => mcp.oauthRequirementKey === reqKey);
  const oauthRequirements = next.requirements.filter(
    (entry) => entry.credentialType === "mcp_oauth",
  );
  const oauthServers = next.mcps.filter((mcp) => mcp.authType === "oauth");
  if (
    !linked.length &&
    oauthRequirements.length === 1 &&
    oauthServers.length === 1
  )
    linked = oauthServers;
  const uids = new Set(linked.map((mcp) => mcp.uid));
  return {
    ...next,
    mcps: next.mcps.map((mcp) =>
      uids.has(mcp.uid)
        ? { ...mcp, oauthRequirementKey: reqKey, url: service.oauth_server_url }
        : mcp,
    ),
  };
}

/** Client-side validation of plugin forms (mirrors backend/apps/plugins/services.py). */

import {
  PLACEHOLDER_EXAMPLE,
  slugify,
  splitCommandLine,
  type PluginFormModel,
  type PluginMcpForm,
  type PluginRequirementForm,
  type VariableRow,
} from "./pluginForms";
import { parseSkillMarkdown } from "./pluginFormImports";
import type { CredentialService } from "./plugins";

const ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;
const HEADER_NAME = /^[A-Za-z0-9!#$%&'*+\-.^_`|~]+$/;
const SLUG_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const KEY_RE = /^[a-z0-9_]+(?:[a-z0-9_-]*[a-z0-9_])?$/i;
const SUPPORTED_PLACEHOLDER =
  /\{\{\s*credential\.([A-Za-z0-9_.-]{1,128})\s*\}\}/g;

function isDerivableSlug(name: string): boolean {
  const slug = slugify(name);
  return !!slug && slug.length <= 255 && SLUG_RE.test(slug);
}

/** How `validatePluginForm` names a skill, e.g. "Skill #2". */
export function skillLabel(index: number): string {
  return `Skill #${String(index + 1)}`;
}

/** How `validatePluginForm` names an MCP server. */
export function mcpLabel(mcp: PluginMcpForm, index: number): string {
  const name = mcp.name.trim();
  return name ? `MCP server "${name}"` : `MCP server #${String(index + 1)}`;
}

/** How `validatePluginForm` names a requirement. */
export function requirementLabel(
  requirement: PluginRequirementForm,
  index: number,
): string {
  const key = requirement.reqKey.trim();
  return key ? `Requirement "${key}"` : `Requirement #${String(index + 1)}`;
}

/** The validation errors of one entry, without its label prefix. */
export function entryErrors(errors: string[], label: string): string[] {
  const prefix = `${label}: `;
  return errors
    .filter((error) => error.startsWith(prefix))
    .map((error) => {
      const text = error.slice(prefix.length);
      return text.charAt(0).toUpperCase() + text.slice(1);
    });
}

/** Errors that belong to no skill, MCP server, requirement or setting. */
export function generalErrors(errors: string[]): string[] {
  return errors.filter(
    (error) =>
      !/^(Skill #\d+|MCP server [#"]|Requirement [#"]|Setting #\d+)/.test(
        error,
      ),
  );
}

/** Extract `credential.KEY` references from a value. */
function referencedPlaceholderKeys(value: string): string[] {
  return [...value.matchAll(SUPPORTED_PLACEHOLDER)].flatMap(([, key]) =>
    key ? [key] : [],
  );
}

function validateCommand(mcp: PluginMcpForm, label: string): string[] {
  const line = mcp.commandLine.trim();
  if (!line) return [`${label}: enter the command that starts the server.`];
  let argv: string[];
  try {
    argv = splitCommandLine(line);
  } catch (cause) {
    return [
      `${label}: ${cause instanceof Error ? cause.message : String(cause)}`,
    ];
  }
  const executable = argv[0] ?? "";
  if (!executable || /[;|&$`]/.test(executable))
    return [
      `${label}: the command must start with a program, not shell syntax.`,
    ];
  if (argv.length > 65 || argv.some((arg) => arg.length > 1024))
    return [`${label}: the command is too long.`];
  return [];
}

function validateUrl(mcp: PluginMcpForm, label: string): string[] {
  const url = mcp.url.trim();
  if (!/^https?:\/\//i.test(url)) return [`${label}: enter an http(s) URL.`];
  try {
    const parsed = new URL(url);
    if (parsed.username || parsed.password || parsed.hash)
      return [`${label}: the URL must not contain a user name or #fragment.`];
  } catch {
    return [`${label}: the URL is not valid.`];
  }
  return url.length > 2048 ? [`${label}: the URL is too long.`] : [];
}

/** What the checks of one MCP server's variables (or headers) share. */
interface VariableChecks {
  label: string;
  command: boolean;
  field: "variable" | "header";
  requirementKeys: Set<string>;
  desktop: PluginMcpForm["desktop"];
  /** Names seen so far (headers case-insensitive). */
  seen: Set<string>;
}

function validateVariables(
  mcp: PluginMcpForm,
  label: string,
  requirementKeys: Set<string>,
): string[] {
  const command = mcp.kind === "command";
  const checks: VariableChecks = {
    label,
    command,
    field: command ? "variable" : "header",
    requirementKeys,
    desktop: mcp.desktop,
    seen: new Set(),
  };
  const errors = mcp.variables.flatMap((row) => variableErrors(row, checks));
  if (
    mcp.authType === "oauth" &&
    mcp.variables.some(
      (row) => row.key.trim().toLowerCase() === "authorization",
    )
  )
    errors.push(`${label}: sign-in manages the Authorization header.`);
  return errors;
}

function variableErrors(row: VariableRow, checks: VariableChecks): string[] {
  const { label, field } = checks;
  const key = row.key.trim();
  if (!key)
    return row.value.trim() ? [`${label}: a ${field} needs a name.`] : [];
  const errors = variableNameErrors(key, checks);
  if (row.value.length > 4096)
    errors.push(`${label}: the value of "${key}" is too long.`);
  errors.push(
    ...(row.secret
      ? secretErrors(row, key, label)
      : valueErrors(row, key, checks)),
  );
  return errors;
}

function variableNameErrors(key: string, checks: VariableChecks): string[] {
  const { label, command, field, seen } = checks;
  const errors: string[] = [];
  if (!(command ? ENV_NAME : HEADER_NAME).test(key) || key.length > 256)
    errors.push(`${label}: "${key}" is not a valid ${field} name.`);
  const folded = command ? key : key.toLowerCase();
  if (seen.has(folded)) errors.push(`${label}: "${key}" is set twice.`);
  seen.add(folded);
  return errors;
}

function secretErrors(row: VariableRow, key: string, label: string): string[] {
  if (row.source === "value" && !row.value && !row.credentialId)
    return [`${label}: enter the secret value of "${key}".`];
  if (row.source === "credential" && !row.credentialId)
    return [`${label}: choose the credential for "${key}".`];
  return [];
}

/** Placeholders must name known requirements; the desktop owns its variables. */
function valueErrors(
  row: VariableRow,
  key: string,
  checks: VariableChecks,
): string[] {
  const { label } = checks;
  const errors = referencedPlaceholderKeys(row.value)
    .filter((ref) => !checks.requirementKeys.has(ref))
    .map(
      (ref) =>
        `${label}: "${key}" uses unknown credential "${ref}"; add it under Advanced.`,
    );
  const stripped = row.value
    .replace(SUPPORTED_PLACEHOLDER, "")
    .replace(SETTING_PLACEHOLDER, "");
  if (/\{\{|\}\}/.test(stripped))
    errors.push(
      `${label}: "${key}" contains an unsupported placeholder (only ${PLACEHOLDER_EXAMPLE}).`,
    );
  if (
    checks.command &&
    ["DISPLAY", "XAUTHORITY"].includes(key) &&
    checks.desktop !== "none"
  )
    errors.push(`${label}: the managed desktop sets ${key} itself.`);
  return errors;
}

/** Client-side validation of the whole form. */
export function validatePluginForm(form: PluginFormModel): string[] {
  return [
    ...pluginNameErrors(form),
    ...form.skills.flatMap(skillErrors),
    ...mcpErrors(form),
    ...requirementErrors(form),
    ...settingErrors(form),
  ];
}

const SETTING_KEY = /^[a-z][a-z0-9_]{0,63}$/;
const SETTING_PLACEHOLDER = /\{\{\s*setting\.([a-z0-9_]{1,64})\s*\}\}/g;

/** How `validatePluginForm` names a setting. */
export function settingLabel(index: number): string {
  return `Setting #${String(index + 1)}`;
}

/** Keys of `{{setting.KEY}}` placeholders in the servers' values. */
function referencedSettingKeys(form: PluginFormModel): string[] {
  const values = form.mcps.flatMap((mcp) => [
    mcp.url,
    mcp.commandLine,
    ...mcp.variables.map((row) => row.value),
  ]);
  return values.flatMap((value) =>
    [...value.matchAll(SETTING_PLACEHOLDER)].map((match) => match[1] ?? ""),
  );
}

function settingErrors(form: PluginFormModel): string[] {
  const settings = form.settings ?? [];
  const errors: string[] = [];
  const seen = new Set<string>();
  settings.forEach((setting, index) => {
    const label = settingLabel(index);
    const key = setting.key.trim();
    if (!SETTING_KEY.test(key))
      errors.push(
        `${label}: the key must start with a letter and use lowercase letters, digits and underscores.`,
      );
    else if (seen.has(key)) errors.push(`${label}: "${key}" is used twice.`);
    seen.add(key);
    if (
      setting.type === "select" &&
      !setting.options.some((option) => option.trim())
    )
      errors.push(`${label}: add the choices.`);
  });
  for (const key of new Set(referencedSettingKeys(form))) {
    if (!seen.has(key))
      errors.push(`{{setting.${key}}} is used but no setting has that key.`);
  }
  return errors;
}

function pluginNameErrors(form: PluginFormModel): string[] {
  const errors: string[] = [];
  const name = form.name.trim();
  if (!name) errors.push("Enter a plugin name.");
  else if (name.length > 255) errors.push("The plugin name is too long.");
  else if (!isDerivableSlug(name))
    errors.push("The plugin name needs letters or digits.");
  if (form.description.trim().length > 10000)
    errors.push("The plugin description is too long.");
  return errors;
}

function skillErrors(skill: PluginFormModel["skills"][number], index: number) {
  const label = skillLabel(index);
  const parsed = parseSkillMarkdown(skill.body);
  const skillName = skill.name.trim() || parsed.name;
  const errors: string[] = [];
  if (!skillName) errors.push(`${label}: enter a name.`);
  else if (!isDerivableSlug(skillName))
    errors.push(`${label}: the name needs letters or digits.`);
  if (!parsed.body.trim()) errors.push(`${label}: write its instructions.`);
  else if (skill.body.length > 200000)
    errors.push(`${label}: the instructions are too long.`);
  if (skill.description.trim().length > 1024)
    errors.push(`${label}: the description must be at most 1024 characters.`);
  return errors;
}

function mcpErrors(form: PluginFormModel): string[] {
  const requirementKeys = new Set(
    form.requirements.map((r) => r.reqKey.trim()).filter(Boolean),
  );
  const oauthKeys = new Set(
    form.requirements
      .filter((r) => r.credentialType === "mcp_oauth" && r.required)
      .map((r) => r.reqKey.trim()),
  );
  const serverNames = new Set<string>();
  return form.mcps.flatMap((mcp, index) => {
    const label = mcpLabel(mcp, index);
    const errors = serverNameErrors(mcp.name.trim(), label, serverNames);
    errors.push(
      ...(mcp.kind === "command"
        ? validateCommand(mcp, label)
        : validateUrl(mcp, label)),
      ...validateVariables(mcp, label, requirementKeys),
    );
    if (mcp.authType === "oauth") {
      if (mcp.kind !== "url")
        errors.push(`${label}: sign-in is only available for URL servers.`);
      if (!oauthKeys.has(mcp.oauthRequirementKey.trim()))
        errors.push(`${label}: choose the OAuth credential to sign in with.`);
    }
    return errors;
  });
}

function serverNameErrors(
  serverName: string,
  label: string,
  seen: Set<string>,
): string[] {
  const errors: string[] = [];
  if (!serverName) errors.push(`${label}: enter a name.`);
  else if (!isDerivableSlug(serverName))
    errors.push(`${label}: the name needs letters or digits.`);
  else if (seen.has(slugify(serverName)))
    errors.push(`${label}: another MCP server has the same name.`);
  seen.add(slugify(serverName));
  return errors;
}

function requirementErrors(form: PluginFormModel): string[] {
  const seenKeys = new Set<string>();
  const seenServices = new Set<string>();
  return form.requirements.flatMap((req, index) => {
    const label = requirementLabel(req, index);
    const errors = requirementKeyErrors(req.reqKey.trim(), label, seenKeys);
    if (req.description.trim().length > 2000)
      errors.push(`${label}: the description is too long.`);
    errors.push(...requirementServiceErrors(form, req, label, seenServices));
    return errors;
  });
}

function requirementKeyErrors(
  key: string,
  label: string,
  seen: Set<string>,
): string[] {
  if (!key) return [`${label}: enter a key.`];
  if (key.length > 255 || !KEY_RE.test(key))
    return [`${label}: use letters, digits, dashes or underscores.`];
  if (seen.has(key)) return [`${label}: the key is used twice.`];
  seen.add(key);
  return [];
}

function requirementServiceErrors(
  form: PluginFormModel,
  req: PluginRequirementForm,
  label: string,
  seenServices: Set<string>,
): string[] {
  if (!req.serviceId) return [`${label}: choose a credential service.`];
  const errors: string[] = [];
  if (seenServices.has(req.serviceId))
    errors.push(`${label}: the credential service is used twice.`);
  seenServices.add(req.serviceId);
  const service = form.availableServices?.find(
    (entry) => entry.id === req.serviceId,
  );
  if (form.availableServices && !service)
    errors.push(`${label}: the credential service is not available here.`);
  if (req.credentialType === "mcp_oauth")
    errors.push(...oauthRequirementErrors(form, req, label, service));
  return errors;
}

/** An OAuth requirement serves exactly one signed-in server at its URL. */
function oauthRequirementErrors(
  form: PluginFormModel,
  req: PluginRequirementForm,
  label: string,
  service: CredentialService | undefined,
): string[] {
  const key = req.reqKey.trim();
  const errors: string[] = [];
  if (!req.required)
    errors.push(`${label}: OAuth credentials must be required.`);
  const servers = form.mcps.filter(
    (mcp) => mcp.authType === "oauth" && mcp.oauthRequirementKey.trim() === key,
  );
  if (servers.length !== 1)
    errors.push(`${label}: use it for exactly one signed-in MCP server.`);
  const expected = service?.oauth_server_url;
  if (!expected) return errors;
  for (const server of servers) {
    if (server.url.trim() !== expected)
      errors.push(`${label}: the server URL must be ${expected}.`);
  }
  return errors;
}

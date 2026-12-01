/** Client-side validation of plugin forms (mirrors backend/apps/plugins/services.py). */

import {
  PLACEHOLDER_EXAMPLE,
  slugify,
  splitCommandLine,
  type PluginFormModel,
  type PluginMcpForm,
  type PluginRequirementForm,
} from "./pluginForms";
import { parseSkillMarkdown } from "./pluginFormImports";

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
  return `Skill #${index + 1}`;
}

/** How `validatePluginForm` names an MCP server. */
export function mcpLabel(mcp: PluginMcpForm, index: number): string {
  const name = mcp.name.trim();
  return name ? `MCP server "${name}"` : `MCP server #${index + 1}`;
}

/** How `validatePluginForm` names a requirement. */
export function requirementLabel(
  requirement: PluginRequirementForm,
  index: number,
): string {
  const key = requirement.reqKey.trim();
  return key ? `Requirement "${key}"` : `Requirement #${index + 1}`;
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

/** Errors that belong to no skill, MCP server or requirement. */
export function generalErrors(errors: string[]): string[] {
  return errors.filter(
    (error) => !/^(Skill #\d+|MCP server [#"]|Requirement [#"])/.test(error),
  );
}

/** Extract `credential.KEY` references from a value. */
export function referencedPlaceholderKeys(value: string): string[] {
  return [...value.matchAll(SUPPORTED_PLACEHOLDER)].map((match) => match[1]!);
}

function validateCommand(mcp: PluginMcpForm, label: string): string[] {
  const line = mcp.commandLine.trim();
  if (!line) return [`${label}: enter the command that starts the server.`];
  let argv: string[];
  try {
    argv = splitCommandLine(line);
  } catch (cause) {
    return [`${label}: ${(cause as Error).message}`];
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

function validateVariables(
  mcp: PluginMcpForm,
  label: string,
  requirementKeys: Set<string>,
): string[] {
  const errors: string[] = [];
  const command = mcp.kind === "command";
  const field = command ? "variable" : "header";
  const seen = new Set<string>();
  for (const row of mcp.variables) {
    const key = row.key.trim();
    if (!key) {
      if (row.value.trim()) errors.push(`${label}: a ${field} needs a name.`);
      continue;
    }
    if (!(command ? ENV_NAME : HEADER_NAME).test(key) || key.length > 256)
      errors.push(`${label}: "${key}" is not a valid ${field} name.`);
    const folded = command ? key : key.toLowerCase();
    if (seen.has(folded)) errors.push(`${label}: "${key}" is set twice.`);
    seen.add(folded);
    if (row.value.length > 4096)
      errors.push(`${label}: the value of "${key}" is too long.`);
    if (row.secret) {
      if (row.source === "value" && !row.value && !row.credentialId)
        errors.push(`${label}: enter the secret value of "${key}".`);
      if (row.source === "credential" && !row.credentialId)
        errors.push(`${label}: choose the credential for "${key}".`);
      continue;
    }
    for (const ref of referencedPlaceholderKeys(row.value)) {
      if (!requirementKeys.has(ref))
        errors.push(
          `${label}: "${key}" uses unknown credential "${ref}"; add it under Advanced.`,
        );
    }
    const stripped = row.value.replace(SUPPORTED_PLACEHOLDER, "");
    if (/\{\{|\}\}/.test(stripped))
      errors.push(
        `${label}: "${key}" contains an unsupported placeholder (only ${PLACEHOLDER_EXAMPLE}).`,
      );
    if (
      command &&
      ["DISPLAY", "XAUTHORITY"].includes(key) &&
      mcp.desktop !== "none"
    )
      errors.push(`${label}: the managed desktop sets ${key} itself.`);
  }
  if (
    mcp.authType === "oauth" &&
    mcp.variables.some(
      (row) => row.key.trim().toLowerCase() === "authorization",
    )
  )
    errors.push(`${label}: sign-in manages the Authorization header.`);
  return errors;
}

/** Client-side validation of the whole form. */
export function validatePluginForm(form: PluginFormModel): string[] {
  const errors: string[] = [];
  const name = form.name.trim();
  if (!name) errors.push("Enter a plugin name.");
  else if (name.length > 255) errors.push("The plugin name is too long.");
  else if (!isDerivableSlug(name))
    errors.push("The plugin name needs letters or digits.");
  if (form.description.trim().length > 10000)
    errors.push("The plugin description is too long.");

  form.skills.forEach((skill, index) => {
    const label = skillLabel(index);
    const parsed = parseSkillMarkdown(skill.body);
    const skillName = skill.name.trim() || parsed.name;
    if (!skillName) errors.push(`${label}: enter a name.`);
    else if (!isDerivableSlug(skillName))
      errors.push(`${label}: the name needs letters or digits.`);
    if (!parsed.body.trim()) errors.push(`${label}: write its instructions.`);
    else if (skill.body.length > 200000)
      errors.push(`${label}: the instructions are too long.`);
    if (skill.description.trim().length > 1024)
      errors.push(`${label}: the description must be at most 1024 characters.`);
  });

  const requirementKeys = new Set(
    form.requirements.map((r) => r.reqKey.trim()).filter(Boolean),
  );
  const oauthKeys = new Set(
    form.requirements
      .filter((r) => r.credentialType === "mcp_oauth" && r.required)
      .map((r) => r.reqKey.trim()),
  );
  const serverNames = new Set<string>();
  form.mcps.forEach((mcp, index) => {
    const label = mcpLabel(mcp, index);
    const serverName = mcp.name.trim();
    if (!serverName) errors.push(`${label}: enter a name.`);
    else if (!isDerivableSlug(serverName))
      errors.push(`${label}: the name needs letters or digits.`);
    else if (serverNames.has(slugify(serverName)))
      errors.push(`${label}: another MCP server has the same name.`);
    serverNames.add(slugify(serverName));
    errors.push(
      ...(mcp.kind === "command"
        ? validateCommand(mcp, label)
        : validateUrl(mcp, label)),
    );
    errors.push(...validateVariables(mcp, label, requirementKeys));
    if (mcp.authType === "oauth") {
      if (mcp.kind !== "url")
        errors.push(`${label}: sign-in is only available for URL servers.`);
      if (!oauthKeys.has(mcp.oauthRequirementKey.trim()))
        errors.push(`${label}: choose the OAuth credential to sign in with.`);
    }
  });

  const seenKeys = new Set<string>();
  const seenServices = new Set<string>();
  form.requirements.forEach((req, index) => {
    const key = req.reqKey.trim();
    const label = requirementLabel(req, index);
    if (!key) errors.push(`${label}: enter a key.`);
    else if (key.length > 255 || !KEY_RE.test(key))
      errors.push(`${label}: use letters, digits, dashes or underscores.`);
    else if (seenKeys.has(key)) errors.push(`${label}: the key is used twice.`);
    else seenKeys.add(key);
    if (req.description.trim().length > 2000)
      errors.push(`${label}: the description is too long.`);
    if (!req.serviceId) {
      errors.push(`${label}: choose a credential service.`);
      return;
    }
    if (seenServices.has(req.serviceId))
      errors.push(`${label}: the credential service is used twice.`);
    seenServices.add(req.serviceId);
    const service = form.availableServices?.find(
      (entry) => entry.id === req.serviceId,
    );
    if (form.availableServices && !service)
      errors.push(`${label}: the credential service is not available here.`);
    if (req.credentialType === "mcp_oauth") {
      if (!req.required)
        errors.push(`${label}: OAuth credentials must be required.`);
      const servers = form.mcps.filter(
        (mcp) =>
          mcp.authType === "oauth" && mcp.oauthRequirementKey.trim() === key,
      );
      if (servers.length !== 1)
        errors.push(`${label}: use it for exactly one signed-in MCP server.`);
      for (const server of servers) {
        if (
          service?.oauth_server_url &&
          server.url.trim() !== service.oauth_server_url
        )
          errors.push(
            `${label}: the server URL must be ${service.oauth_server_url}.`,
          );
      }
    }
  });
  return errors;
}

/**
 * Conversion between `Plugin` API objects and plugin editor forms: secret
 * variables become credential requirements bound as `{{credential.KEY}}`.
 */

import type {
  Plugin,
  PluginCreateIn,
  PluginCredentialRequirement,
  PluginCredentialRequirementIn,
  PluginMcpServerIn,
  PluginSkillIn,
  PluginUpdateIn,
} from "./plugins";
import { boundCredentialKey } from "./plugins";
import {
  emptyVariableRow,
  joinCommandLine,
  newUid,
  secretKey,
  splitCommandLine,
  toServiceType,
  type PluginFormModel,
  type PluginMcpForm,
  type PluginRequirementForm,
  type PluginSkillForm,
  type VariableRow,
} from "./pluginForms";

function variablesFrom(
  mapping: Record<string, string> | undefined,
  requirements: Map<string, PluginCredentialRequirement>,
): VariableRow[] {
  return Object.entries(mapping ?? {}).map(([key, value]) => {
    const bound = boundCredentialKey(value);
    const requirement = bound ? requirements.get(bound) : undefined;
    if (!requirement) return { ...emptyVariableRow(key, value), secret: false };
    return {
      ...emptyVariableRow(key),
      secret: true,
      source: requirement.credential_id ? "value" : "per_user",
      credentialId: requirement.credential_id ?? "",
      credentialName: requirement.credential_name,
      serviceId: requirement.service_id,
      requirementKey: requirement.key,
      required: requirement.required,
      description: requirement.description,
    };
  });
}

/** Requirement keys bound to a variable of any server. */
function boundRequirementKeys(plugin: Plugin): Set<string> {
  const keys = new Set<string>();
  for (const server of plugin.mcp_servers) {
    const mapping = server.transport === "stdio" ? server.env : server.headers;
    for (const value of Object.values(mapping)) {
      const key = boundCredentialKey(value);
      if (key) keys.add(key);
    }
  }
  return keys;
}

type PluginMcpServer = Plugin["mcp_servers"][number];

function mcpToForm(
  server: PluginMcpServer,
  requirements: Map<string, PluginCredentialRequirement>,
): PluginMcpForm {
  const command = server.transport === "stdio";
  return {
    uid: newUid("mcp"),
    id: server.id,
    name: server.name,
    kind: command ? "command" : "url",
    commandLine: command
      ? joinCommandLine([server.command, ...server.args])
      : "",
    url: command ? "" : server.url,
    transport: server.transport === "sse" ? "sse" : "streamable_http",
    variables: variablesFrom(
      command ? server.env : server.headers,
      requirements,
    ),
    authType: server.auth_type,
    oauthRequirementKey: server.oauth_requirement_key,
    cwd: server.cwd || "/workspace",
    desktop: server.resources.desktop
      ? server.resources.desktop.activation
      : "none",
    toolPolicy: server.tool_policy,
    runtimeArtifact: server.runtime_artifact,
  };
}

/** Build an editable form from an existing plugin. */
export function pluginToForm(plugin: Plugin): PluginFormModel {
  const requirements = new Map(
    plugin.credential_requirements.map((r) => [r.key, r]),
  );
  const bound = boundRequirementKeys(plugin);
  return {
    // Imports set it; stored plugins keep their source unless re-imported.
    source: undefined,
    name: plugin.name,
    description: plugin.description,
    scope: plugin.scope === "organization" ? "organization" : "personal",
    skills: [...plugin.skills]
      .sort((a, b) => a.position - b.position)
      .map((skill) => ({
        uid: newUid("skill"),
        id: skill.id,
        name: skill.name,
        description: skill.description,
        body: skill.body,
      })),
    mcps: plugin.mcp_servers.map((server) => mcpToForm(server, requirements)),
    requirements: plugin.credential_requirements
      .filter((r) => !bound.has(r.key))
      .map((r) => ({
        uid: newUid("req"),
        reqKey: r.key,
        description: r.description,
        required: r.required,
        serviceId: r.service_id,
        credentialType: toServiceType(r.credential_type),
        credentialId: r.credential_id ?? "",
      })),
  };
}

/**
 * Variables of one server as the backend stores them: plain values as
 * they are, secrets as `{{credential.KEY}}` of their requirement.
 */
function serverVariables(rows: VariableRow[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const row of rows) {
    const key = row.key.trim();
    if (!key) continue;
    out[key] = row.secret
      ? `{{credential.${row.requirementKey || secretKey(key)}}}`
      : row.value;
  }
  return out;
}

/** The credential requirement a secret variable stands for. */
function secretRequirement(
  row: VariableRow,
  pluginName: string,
): PluginCredentialRequirementIn {
  const name = row.key.trim();
  const service = row.serviceId
    ? { service_id: row.serviceId }
    : {
        new_service: {
          name: pluginName ? `${name} (${pluginName})` : name,
          env_var_name: name,
        },
      };
  const base = {
    key: row.requirementKey || secretKey(name),
    required: row.required,
    ...(row.description.trim() ? { description: row.description.trim() } : {}),
    ...service,
  };
  if (row.source === "per_user") return { ...base, credential_id: null };
  if (row.source === "credential")
    return { ...base, credential_id: row.credentialId || null };
  return {
    ...base,
    credential_id: row.credentialId || null,
    ...(row.value ? { value: row.value } : {}),
  };
}

function skillToIn(skill: PluginSkillForm, index: number): PluginSkillIn {
  return {
    ...(skill.id ? { id: skill.id } : {}),
    name: skill.name.trim(),
    slug: "",
    description: skill.description.trim(),
    body: skill.body,
    position: index,
  };
}

function mcpToIn(mcp: PluginMcpForm): PluginMcpServerIn {
  const base: PluginMcpServerIn = {
    ...(mcp.id ? { id: mcp.id } : {}),
    name: mcp.name.trim(),
    slug: "",
    ...(mcp.toolPolicy ? { tool_policy: mcp.toolPolicy } : {}),
    ...(mcp.runtimeArtifact ? { runtime_artifact: mcp.runtimeArtifact } : {}),
    auth_type: mcp.authType,
    oauth_requirement_key:
      mcp.authType === "oauth" ? mcp.oauthRequirementKey.trim() : "",
  };
  if (mcp.kind === "command") {
    let argv: string[] = [];
    try {
      argv = splitCommandLine(mcp.commandLine.trim());
    } catch {
      argv = [mcp.commandLine.trim()];
    }
    return {
      ...base,
      transport: "stdio",
      command: argv[0] ?? "",
      args: argv.slice(1),
      cwd: mcp.cwd || "/workspace",
      env: serverVariables(mcp.variables),
      resources:
        mcp.desktop === "none" ? {} : { desktop: { activation: mcp.desktop } },
      url: "",
      headers: {},
    };
  }
  return {
    ...base,
    transport: mcp.transport,
    command: "",
    args: [],
    env: {},
    resources: {},
    url: mcp.url.trim(),
    headers: serverVariables(mcp.variables),
  };
}

function requirementToIn(
  req: PluginRequirementForm,
): PluginCredentialRequirementIn {
  return {
    key: req.reqKey.trim(),
    description: req.description.trim(),
    required: req.required,
    service_id: req.serviceId,
    credential_id: req.credentialId || null,
  };
}

/** Every credential requirement: secret variables first, then the rest. */
function formRequirements(
  form: PluginFormModel,
): PluginCredentialRequirementIn[] {
  const byKey = new Map<string, PluginCredentialRequirementIn>();
  for (const mcp of form.mcps) {
    for (const row of mcp.variables) {
      if (!row.secret || !row.key.trim()) continue;
      const requirement = secretRequirement(row, form.name.trim());
      if (!byKey.has(requirement.key)) byKey.set(requirement.key, requirement);
    }
  }
  for (const requirement of form.requirements.map(requirementToIn)) {
    if (!byKey.has(requirement.key)) byKey.set(requirement.key, requirement);
  }
  return [...byKey.values()];
}

/** The fields a create and an update payload share. */
function formPayload(form: PluginFormModel) {
  const source = form.source;
  return {
    name: form.name.trim(),
    slug: "",
    description: form.description.trim(),
    skills: form.skills.map(skillToIn),
    mcp_servers: form.mcps.map(mcpToIn),
    credential_requirements: formRequirements(form),
    ...(source
      ? {
          registry_name: source.registryName,
          registry_version: source.registryVersion,
          website_url: source.websiteUrl,
          repository_url: source.repositoryUrl,
        }
      : {}),
  };
}

/** Normalize the form into a create payload. */
export function formToCreateIn(form: PluginFormModel): PluginCreateIn {
  const icon = form.source?.icon;
  return { ...formPayload(form), scope: form.scope, ...(icon ? { icon } : {}) };
}

/**
 * Normalize the form into an update payload (lists replace fully). A
 * registry import also replaces the icon; without one it is removed.
 */
export function formToUpdateIn(form: PluginFormModel): PluginUpdateIn {
  return {
    ...formPayload(form),
    ...(form.source ? { icon: form.source.icon ?? "" } : {}),
  };
}

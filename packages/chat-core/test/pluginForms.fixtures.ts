/** Plugins, credential services and plugin forms for the plugin form tests. */
import type { CredentialService, Plugin } from "../src/plugins";
import {
  buildPluginMcpServer,
  pluginExtras,
  buildPluginSkill,
} from "../src/plugins.fixtures";
import { emptyPluginForm, type PluginFormModel } from "../src/pluginForms";

/** An active env credential service of `org-1`; `overrides` set what a test checks. */
export function credentialService(
  overrides: Partial<CredentialService>,
): CredentialService {
  return {
    id: "svc",
    name: "API Key",
    slug: "api-key",
    description: "",
    credential_type: "env",
    env_var_name: "API_KEY",
    target_path: "",
    label: "",
    organization_id: "org-1",
    oauth_server_url: "",
    is_active: true,
    ...overrides,
  };
}

/**
 * A personal plugin with two skills (out of position order), one stdio GitHub
 * server whose token is a saved credential, and that credential's requirement.
 */
export function savedPlugin(overrides: Partial<Plugin> = {}): Plugin {
  return {
    id: "p1",
    name: "GitHub tools",
    slug: "github-tools",
    description: "Issues and PRs",
    origin: "personal",
    scope: "personal",
    icon_url: null,
    website_url: "",
    repository_url: "",
    registry_name: "",
    registry_version: "",
    enabled: true,
    published: true,
    organization_id: null,
    is_global: false,
    org_enabled: false,
    available: true,
    editable: true,
    skills: [
      buildPluginSkill({
        id: "s2",
        name: "Second",
        slug: "second",
        description: "",
        body: "B",
        position: 1,
      }),
      buildPluginSkill({
        id: "s1",
        name: "Review",
        slug: "review",
        description: "Review PRs",
        body: "Look closely.",
        position: 0,
      }),
    ],
    mcp_servers: [
      buildPluginMcpServer({
        id: "m1",
        name: "GitHub",
        slug: "github",
        transport: "stdio",
        command: "npx",
        args: ["-y", "@modelcontextprotocol/server-github", "a b"],
        cwd: "/workspace",
        env: { LOG_LEVEL: "info", GITHUB_TOKEN: "{{credential.github_token}}" },
        url: "",
        headers: {},
        auth_type: "none",
        oauth_requirement_key: "",
        resources: { desktop: { activation: "first_tool" } },
      }),
    ],
    credential_requirements: [
      {
        id: "r1",
        key: "github_token",
        description: "",
        required: true,
        service_id: "svc-gh",
        service_name: "GITHUB_TOKEN (GitHub tools)",
        service_slug: "github-token-github-tools",
        credential_type: "env",
        credential_id: "c1",
        credential_name: "GitHub tools: GITHUB_TOKEN",
        credential_scope: "personal",
      },
    ],
    ...pluginExtras(),
    created_at: "",
    updated_at: "",
    ...overrides,
  };
}

/** An empty plugin form named "Tools"; `overrides` set what a test checks. */
export function pluginForm(
  overrides: Partial<PluginFormModel> = {},
): PluginFormModel {
  return { ...emptyPluginForm(), name: "Tools", ...overrides };
}

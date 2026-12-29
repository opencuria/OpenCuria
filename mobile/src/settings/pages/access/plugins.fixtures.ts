/** Plugins, the catalog and editor clients shared by the plugin page tests. */
import type { Plugin } from "@opencuria/chat-core/plugins";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { ResourceStore } from "../../resources";
import { mockClient, testCredential, testService } from "../../testUtils";
import type { PluginDraft } from "./pluginDraft";
import {
  buildPluginMcpServer,
  pluginExtras,
  buildPluginSkill,
} from "@opencuria/chat-core/plugins.fixtures";

export const plugin = (overrides: Partial<Plugin> = {}): Plugin => ({
  id: "p1",
  name: "Browser",
  slug: "browser",
  description: "Browser automation",
  origin: "organization",
  scope: "organization",
  icon_url: null,
  website_url: "",
  repository_url: "",
  registry_name: "",
  registry_version: "",
  enabled: true,
  published: true,
  organization_id: "org-1",
  is_global: false,
  org_enabled: false,
  available: false,
  editable: true,
  skills: [
    buildPluginSkill({
      id: "k1",
      name: "Basics",
      slug: "basics",
      description: "Opens and reads web pages.",
      body: "Use the browser.",
      position: 0,
    }),
  ],
  mcp_servers: [
    buildPluginMcpServer({
      id: "m1",
      name: "Browser",
      slug: "browser",
      command: "npx",
      args: ["-y", "browser-mcp"],
      cwd: "/workspace",
      env: { API_TOKEN: "{{credential.api_token}}" },
    }),
  ],
  credential_requirements: [
    {
      id: "r1",
      key: "token",
      description: "",
      required: true,
      service_id: "svc-env",
      service_name: "GitHub",
      service_slug: "github",
      credential_type: "env",
      credential_id: null,
      credential_name: "",
      credential_scope: "",
    },
    {
      id: "r2",
      key: "api_token",
      description: "",
      required: true,
      service_id: "svc-api",
      service_name: "API_TOKEN (Browser)",
      service_slug: "api-token-browser",
      credential_type: "env",
      credential_id: "cred-api",
      credential_name: "Browser: API_TOKEN",
      credential_scope: "organization",
    },
  ],
  ...pluginExtras(),
  created_at: "2026-10-01T00:00:00Z",
  updated_at: "2026-10-01T00:00:00Z",
  ...overrides,
});

export const catalog = [
  plugin(),
  plugin({
    id: "p2",
    name: "Notes",
    origin: "personal",
    scope: "personal",
    organization_id: null,
    available: true,
    skills: [],
    mcp_servers: [],
  }),
  plugin({
    id: "p3",
    name: "OpenCuria Control",
    origin: "catalog",
    scope: "builtin",
    icon_url: `/plugins/icons/${"a".repeat(64)}/`,
    organization_id: null,
    is_global: true,
    org_enabled: true,
    available: true,
    editable: false,
    mcp_servers: [],
  }),
];

/** The form of draft "d1", which every editor test creates first. */
export function draftForm(resources: ResourceStore): PluginDraft["form"] {
  const draft = resources.get<PluginDraft>("plugin-draft:d1").data;
  if (!draft) throw new Error("No plugin draft d1.");
  return draft.form;
}

/** A draft as the editor pages share it. */
export function draftStore(form: PluginDraft["form"], pluginId: string | null) {
  const resources = new ResourceStore();
  resources.set<PluginDraft>("plugin-draft:d1", { pluginId, form });
  return resources;
}

export const editorClient = (
  plugins: Partial<OpenCuriaClient["plugins"]> = {},
) =>
  mockClient({
    credentials: {
      listServices: jest.fn(() => Promise.resolve([testService({})])),
      list: jest.fn(() =>
        Promise.resolve([
          testCredential({}),
          testCredential({
            id: "cred-team",
            name: "Team key",
            scope: "organization",
            service_id: "svc-team",
            service_name: "Team key",
          }),
        ]),
      ),
    },
    plugins: { list: jest.fn(() => Promise.resolve([])), ...plugins },
  });

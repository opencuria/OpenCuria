import { describe, expect, it } from "vitest";
import { buildPluginMcpServer } from "../src/plugins.fixtures";
import {
  emptyMcpForm,
  emptyRequirementForm,
  emptySkillForm,
  emptyVariableRow,
  isSavedSecret,
} from "../src/pluginForms";
import {
  formToCreateIn,
  formToUpdateIn,
  pluginToForm,
} from "../src/pluginFormPayloads";
import { itemAt } from "../src/lists";
import { pluginForm, savedPlugin } from "./pluginForms.fixtures";

describe("plugin <-> form", () => {
  it("round-trips skills, servers and saved secrets", () => {
    const model = pluginToForm(savedPlugin());
    expect(model.scope).toBe("personal");
    expect(model.skills.map((skill) => skill.id)).toEqual(["s1", "s2"]);
    const server = itemAt(model.mcps, 0);
    expect(server.kind).toBe("command");
    expect(server.commandLine).toBe(
      "npx -y @modelcontextprotocol/server-github 'a b'",
    );
    expect(
      server.variables.map((row) => [
        row.key,
        row.secret,
        row.source,
        row.credentialName,
      ]),
    ).toEqual([
      ["LOG_LEVEL", false, "value", ""],
      ["GITHUB_TOKEN", true, "value", "GitHub tools: GITHUB_TOKEN"],
    ]);
    expect(isSavedSecret(itemAt(server.variables, 1))).toBe(true);
    // The secret's requirement belongs to its variable, not the advanced list.
    expect(model.requirements).toEqual([]);
    const payload = formToUpdateIn(model);
    expect(payload.skills?.[0]).toMatchObject({
      id: "s1",
      name: "Review",
      description: "Review PRs",
      position: 0,
      slug: "",
    });
    expect(payload.mcp_servers?.[0]).toMatchObject({
      id: "m1",
      transport: "stdio",
      command: "npx",
      args: ["-y", "@modelcontextprotocol/server-github", "a b"],
      env: { LOG_LEVEL: "info", GITHUB_TOKEN: "{{credential.github_token}}" },
      resources: { desktop: { activation: "first_tool" } },
      url: "",
      headers: {},
    });
    // An empty saved secret keeps its credential: no value is sent.
    expect(payload.credential_requirements).toEqual([
      {
        key: "github_token",
        required: true,
        service_id: "svc-gh",
        credential_id: "c1",
      },
    ]);
    expect(payload).not.toHaveProperty("scope");
    expect(JSON.stringify(payload)).not.toMatch(/timeout/);
  });

  it("sends new secret values and the chosen scope on create", () => {
    const server = {
      ...emptyMcpForm("url"),
      name: "Docs",
      url: "https://mcp.example.com/mcp",
      variables: [
        { ...emptyVariableRow("Authorization", "Bearer t"), secret: true },
        emptyVariableRow("X-Team", "core"),
      ],
    };
    const payload = formToCreateIn(
      pluginForm({ scope: "organization", mcps: [server] }),
    );
    expect(payload.scope).toBe("organization");
    expect(payload.mcp_servers?.[0]).toMatchObject({
      transport: "streamable_http",
      url: "https://mcp.example.com/mcp",
      headers: {
        Authorization: "{{credential.authorization}}",
        "X-Team": "core",
      },
      command: "",
      args: [],
      env: {},
    });
    // A new secret becomes a credential service of the plugin with its value.
    expect(payload.credential_requirements).toEqual([
      {
        key: "authorization",
        required: true,
        new_service: {
          name: "Authorization (Tools)",
          env_var_name: "Authorization",
        },
        credential_id: null,
        value: "Bearer t",
      },
    ]);
  });

  it("links a chosen credential or leaves the secret to each workspace", () => {
    const server = {
      ...emptyMcpForm("command"),
      name: "Cmd",
      commandLine: "npx -y pkg",
      variables: [
        {
          ...emptyVariableRow("API_KEY"),
          source: "credential" as const,
          credentialId: "c9",
          credentialName: "Team key",
          serviceId: "svc-key",
        },
        { ...emptyVariableRow("OTHER_TOKEN"), source: "per_user" as const },
      ],
    };
    const payload = formToCreateIn(pluginForm({ mcps: [server] }));
    expect(payload.mcp_servers?.[0]?.env).toEqual({
      API_KEY: "{{credential.api_key}}",
      OTHER_TOKEN: "{{credential.other_token}}",
    });
    expect(payload.credential_requirements).toEqual([
      {
        key: "api_key",
        required: true,
        service_id: "svc-key",
        credential_id: "c9",
      },
      {
        key: "other_token",
        required: true,
        new_service: {
          name: "OTHER_TOKEN (Tools)",
          env_var_name: "OTHER_TOKEN",
        },
        credential_id: null,
      },
    ]);
  });

  it("reads URL servers, unbound requirements and per-workspace secrets", () => {
    const model = pluginToForm(
      savedPlugin({
        origin: "catalog",
        scope: "builtin",
        mcp_servers: [
          buildPluginMcpServer({
            id: "m2",
            name: "Events",
            transport: "sse",
            url: "https://mcp.example.com/sse",
            headers: { "X-Key": "{{credential.events_key}}", Accept: "json" },
            auth_type: "oauth",
            oauth_requirement_key: "events_oauth",
          }),
        ],
        credential_requirements: [
          {
            id: "r2",
            key: "events_key",
            description: "Events API key",
            required: false,
            service_id: "svc-ev",
            service_name: "X-Key",
            service_slug: "x-key",
            credential_type: "env",
            credential_id: null,
            credential_name: "",
            credential_scope: "",
          },
          {
            id: "r3",
            key: "events_oauth",
            description: "",
            required: true,
            service_id: "svc-oauth",
            service_name: "Events OAuth",
            service_slug: "events-oauth",
            credential_type: "mcp_oauth",
            credential_id: "c-oauth",
            credential_name: "Events",
            credential_scope: "personal",
          },
        ],
      }),
    );
    // Only organization plugins keep their scope; any other edits as personal.
    expect(model.scope).toBe("personal");
    const server = itemAt(model.mcps, 0);
    expect(server).toMatchObject({
      kind: "url",
      commandLine: "",
      url: "https://mcp.example.com/sse",
      transport: "sse",
      authType: "oauth",
      oauthRequirementKey: "events_oauth",
      cwd: "/workspace",
      desktop: "none",
    });
    expect(
      server.variables.map((row) => [
        row.key,
        row.secret,
        row.source,
        row.required,
        row.description,
      ]),
    ).toEqual([
      ["X-Key", true, "per_user", false, "Events API key"],
      ["Accept", false, "value", true, ""],
    ]);
    // The OAuth requirement is bound to no variable: it stays in the list.
    expect(model.requirements).toEqual([
      expect.objectContaining({
        reqKey: "events_oauth",
        serviceId: "svc-oauth",
        credentialType: "mcp_oauth",
        credentialId: "c-oauth",
      }),
    ]);
  });

  it("normalizes new entries and keeps the first requirement of a key", () => {
    const payload = formToCreateIn(
      pluginForm({
        name: "  Tools  ",
        description: "  Helpers  ",
        skills: [
          { ...emptySkillForm(), name: " One ", description: " d ", body: "b" },
        ],
        mcps: [
          {
            ...emptyMcpForm("command"),
            name: " Broken ",
            commandLine: 'run "unterminated',
            desktop: "none",
            authType: "oauth",
            oauthRequirementKey: " ignored ",
            variables: [
              emptyVariableRow("", "dropped without a name"),
              {
                ...emptyVariableRow("TOKEN", "v1"),
                secret: true,
                description: "  first  ",
              },
              { ...emptyVariableRow("TOKEN", "v2"), secret: true },
            ],
          },
        ],
        requirements: [
          { ...emptyRequirementForm(), reqKey: "token", serviceId: "svc-x" },
          {
            ...emptyRequirementForm(),
            reqKey: " extra ",
            description: " more ",
            serviceId: "svc-y",
            credentialId: "c-y",
          },
        ],
      }),
    );
    expect(payload).toMatchObject({
      name: "Tools",
      slug: "",
      description: "Helpers",
      scope: "personal",
    });
    expect(payload.skills).toEqual([
      { name: "One", slug: "", description: "d", body: "b", position: 0 },
    ]);
    // A command line that does not split is sent as the program itself.
    expect(payload.mcp_servers?.[0]).toMatchObject({
      name: "Broken",
      command: 'run "unterminated',
      args: [],
      resources: {},
      env: { TOKEN: "{{credential.token}}" },
      oauth_requirement_key: "ignored",
    });
    expect(payload.mcp_servers?.[0]).not.toHaveProperty("id");
    expect(payload.credential_requirements).toEqual([
      {
        key: "token",
        required: true,
        description: "first",
        new_service: { name: "TOKEN (Tools)", env_var_name: "TOKEN" },
        credential_id: null,
        value: "v1",
      },
      {
        key: "extra",
        description: "more",
        required: true,
        service_id: "svc-y",
        credential_id: "c-y",
      },
    ]);
  });
});

describe("registry sources", () => {
  const source = {
    icon: "a".repeat(64),
    registryName: "app.linear/linear",
    registryVersion: "1.0.2",
    websiteUrl: "https://linear.app",
    repositoryUrl: "",
  };

  it("sends where a new plugin came from, its icon only when it has one", () => {
    const payload = formToCreateIn(pluginForm({ name: "Linear", source }));

    expect(payload).toMatchObject({
      icon: source.icon,
      registry_name: "app.linear/linear",
      registry_version: "1.0.2",
      website_url: "https://linear.app",
      repository_url: "",
    });
    expect(
      formToCreateIn(pluginForm({ source: { ...source, icon: null } })),
    ).not.toHaveProperty("icon");
    expect(formToCreateIn(pluginForm({}))).not.toHaveProperty("registry_name");
  });

  it("replaces the icon of an edited plugin only when it was imported again", () => {
    expect(formToUpdateIn(pluginForm({ source })).icon).toBe(source.icon);
    expect(
      formToUpdateIn(pluginForm({ source: { ...source, icon: null } })).icon,
    ).toBe("");
    const untouched = formToUpdateIn(pluginToForm(savedPlugin()));
    expect(untouched).not.toHaveProperty("icon");
    expect(untouched).not.toHaveProperty("registry_name");
  });
});

import { describe, expect, it } from "vitest";
import {
  emptyMcpForm,
  emptyPluginForm,
  emptySkillForm,
} from "../src/pluginForms";
import type { RegistryImport } from "../src/plugins";
import { credentialService } from "./pluginForms.fixtures";
import {
  applyRegistryImport,
  applySkillMarkdown,
  parseMcpConfig,
  parseSkillMarkdown,
} from "../src/pluginFormImports";

describe("SKILL.md", () => {
  it("splits frontmatter name and description from the body", () => {
    expect(
      parseSkillMarkdown(
        "---\nName: \"pr-review\"\ndescription: 'Review PRs'\n---\n\n# Steps\nLook.\n",
      ),
    ).toEqual({
      name: "pr-review",
      description: "Review PRs",
      body: "# Steps\nLook.",
    });
    expect(
      parseSkillMarkdown(
        "---\r\nname: x\r\ndescription: |\r\n  line one\r\n\r\n  line two\r\nother: y\r\n---\r\nBody",
      ),
    ).toEqual({ name: "x", description: "line one\nline two", body: "Body" });
    // Folded scalars join their lines with spaces.
    expect(
      parseSkillMarkdown("---\ndescription: >-\n  a\n  b\n---\n").description,
    ).toBe("a b");
  });

  it("treats text without frontmatter as the body", () => {
    expect(parseSkillMarkdown("  Just do it.\n")).toEqual({
      name: "",
      description: "",
      body: "Just do it.",
    });
    // An unclosed frontmatter block is no frontmatter.
    expect(parseSkillMarkdown("---\nname: x\nbody").name).toBe("");
  });

  it("fills only an empty name or description from pasted frontmatter", () => {
    const pasted =
      "---\nname: code_review-helper\ndescription: Reviews\n---\nSteps";
    expect(applySkillMarkdown(emptySkillForm(), pasted)).toMatchObject({
      name: "Code review helper",
      description: "Reviews",
      body: "Steps",
    });
    const named = { ...emptySkillForm(), name: "Mine", description: "Kept" };
    expect(applySkillMarkdown(named, pasted)).toMatchObject({
      name: "Mine",
      description: "Kept",
      body: "Steps",
    });
    // Without frontmatter the text replaces the body verbatim.
    expect(applySkillMarkdown(named, "  raw body ")).toMatchObject({
      name: "Mine",
      body: "  raw body ",
    });
  });
});

describe("MCP imports", () => {
  it("reads the mcpServers JSON of Claude and Cursor", () => {
    const result = parseMcpConfig(
      JSON.stringify({
        mcpServers: {
          github: {
            command: "npx",
            args: ["-y", "@modelcontextprotocol/server-github"],
            env: { GITHUB_PERSONAL_ACCESS_TOKEN: "<YOUR_TOKEN>", MODE: "full" },
          },
          docs: { url: "https://mcp.example.com/sse" },
          remote: {
            type: "http",
            url: "https://api.example.com/mcp",
            headers: { Authorization: "Bearer ${TOKEN}" },
          },
        },
      }),
    );
    expect(result.error).toBeUndefined();
    const [github, docs, remote] = result.servers;
    expect(github).toMatchObject({
      name: "Github",
      kind: "command",
      commandLine: "npx -y @modelcontextprotocol/server-github",
    });
    expect(
      github?.variables.map((row) => [row.key, row.value, row.secret]),
    ).toEqual([
      ["GITHUB_PERSONAL_ACCESS_TOKEN", "", true],
      ["MODE", "full", false],
    ]);
    expect(docs).toMatchObject({ kind: "url", transport: "sse" });
    expect(remote).toMatchObject({ transport: "streamable_http" });
    expect(remote?.variables[0]).toMatchObject({
      key: "Authorization",
      value: "",
      secret: true,
    });
  });

  it("reads VS Code servers, a bare server and non-string values", () => {
    const vscode = parseMcpConfig(
      JSON.stringify({
        servers: {
          "my-tools": {
            command: "uvx",
            args: ["mcp-server-time", 3],
            env: { RETRIES: 2, VERBOSE: true, OPTS: { a: 1 }, NONE: null },
          },
          note: "not a server",
        },
      }),
    );
    expect(vscode.servers).toHaveLength(1);
    expect(vscode.servers[0]).toMatchObject({
      name: "My tools",
      commandLine: "uvx mcp-server-time 3",
    });
    expect(vscode.servers[0]?.variables.map((row) => row.value)).toEqual([
      "2",
      "true",
      '{"a":1}',
      "",
    ]);
    const bare = parseMcpConfig(
      '{"transport": "SSE", "url": "https://events.example.com/stream"}',
    );
    expect(bare.servers[0]).toMatchObject({
      name: "Events",
      transport: "sse",
      url: "https://events.example.com/stream",
    });
  });

  it("names servers after the package or host they start", () => {
    const names = [
      "npx -y @modelcontextprotocol/server-filesystem@1.2.0 /tmp",
      "npx -y @notionhq/mcp",
      "pnpm dlx mcp-server-fetch",
      "uvx weather-mcp-server --verbose",
      "https://www.mcp.linear.app/sse",
      "my-binary",
    ].map((text) => parseMcpConfig(text).servers[0]?.name);
    expect(names).toEqual([
      "Filesystem",
      "Notionhq",
      "Fetch",
      "Weather",
      "Linear",
      "My binary",
    ]);
  });

  it("strips the claude and codex add prefix from a command line", () => {
    const result = parseMcpConfig(
      "claude mcp add github -- npx -y @modelcontextprotocol/server-github",
    );
    expect(result.servers[0]).toMatchObject({
      kind: "command",
      commandLine: "npx -y @modelcontextprotocol/server-github",
      name: "Github",
    });
  });

  it("explains what it cannot read", () => {
    expect(parseMcpConfig("   ")).toEqual({
      servers: [],
      error: "Paste a configuration first.",
    });
    expect(parseMcpConfig("{oops")).toEqual({
      servers: [],
      error: "This is not valid JSON.",
    });
    expect(parseMcpConfig('{"mcpServers": {"x": {"name": "y"}}}')).toEqual({
      servers: [],
      error: "No MCP server found. Expected `command` or `url` entries.",
    });
    expect(parseMcpConfig("[1, 2]").error).toMatch(/No MCP server found/);
    const unterminated = parseMcpConfig('npx "oops');
    expect(unterminated.servers).toEqual([]);
    expect(unterminated.error).toMatch(/Unterminated/);
  });
});

describe("MCP Registry imports", () => {
  const entry: RegistryImport = {
    name: "Linear",
    description: "Issues and projects.",
    registry_name: "app.linear/linear",
    registry_version: "1.0.2",
    website_url: "https://linear.app",
    repository_url: "",
    icon: "b".repeat(64),
    icon_url: `/plugins/icons/${"b".repeat(64)}/`,
    mcp_config: {
      mcpServers: {
        linear: { type: "http", url: "https://mcp.linear.app/mcp" },
      },
    },
    auth: "none",
    oauth_service_id: null,
  };
  const oauthService = credentialService({
    id: "svc-linear",
    name: "Linear OAuth",
    credential_type: "mcp_oauth",
    oauth_server_url: "https://mcp.linear.app/mcp",
    organization_id: null,
  });

  it("fills an empty name and description, adds the server and the source", () => {
    const { form, servers, oauthUnavailable } = applyRegistryImport(
      emptyPluginForm(),
      entry,
      [],
    );

    expect(form.name).toBe("Linear");
    expect(form.description).toBe("Issues and projects.");
    expect(form.mcps).toEqual(servers);
    expect(servers[0]).toMatchObject({
      url: "https://mcp.linear.app/mcp",
      transport: "streamable_http",
      authType: "none",
    });
    expect(form.source).toEqual({
      icon: entry.icon,
      registryName: "app.linear/linear",
      registryVersion: "1.0.2",
      websiteUrl: "https://linear.app",
      repositoryUrl: "",
    });
    expect(oauthUnavailable).toBe(false);
  });

  it("keeps what the user typed and the servers they added", () => {
    const typed = {
      ...emptyPluginForm(),
      name: "Mine",
      description: "Own words",
      mcps: [emptyMcpForm()],
    };

    const { form } = applyRegistryImport(typed, { ...entry, icon: null }, []);

    expect([form.name, form.description, form.mcps.length]).toEqual([
      "Mine",
      "Own words",
      2,
    ]);
    expect(form.source?.icon).toBeNull();
  });

  it("signs an OAuth remote in through the matching service", () => {
    const { form, oauthUnavailable } = applyRegistryImport(
      emptyPluginForm(),
      { ...entry, auth: "oauth", oauth_service_id: "svc-linear" },
      [oauthService],
    );

    const [requirement] = form.requirements;
    expect(requirement).toMatchObject({
      serviceId: "svc-linear",
      credentialType: "mcp_oauth",
      reqKey: "linear_oauth",
    });
    expect(form.mcps[0]).toMatchObject({
      authType: "oauth",
      oauthRequirementKey: "linear_oauth",
    });
    expect(oauthUnavailable).toBe(false);
  });

  it("tells when no OAuth service exists for the remote", () => {
    const { form, oauthUnavailable } = applyRegistryImport(
      emptyPluginForm(),
      { ...entry, auth: "oauth" },
      [oauthService],
    );

    expect(oauthUnavailable).toBe(true);
    expect(form.requirements).toEqual([]);
    expect(form.mcps[0]?.authType).toBe("none");
  });

  it("adds nothing for a config without servers", () => {
    const { form, oauthUnavailable } = applyRegistryImport(
      emptyPluginForm(),
      { ...entry, auth: "oauth", mcp_config: {} },
      [oauthService],
    );

    expect([form.mcps, oauthUnavailable]).toEqual([[], false]);
  });
});

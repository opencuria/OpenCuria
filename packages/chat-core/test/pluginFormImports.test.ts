import { describe, expect, it } from "vitest";
import { emptySkillForm } from "../src/pluginForms";
import {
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

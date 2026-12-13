import { emptyMcpForm } from "@opencuria/chat-core/pluginForms";
import { buildPluginMcpServer } from "@opencuria/chat-core/plugins.fixtures";
import { plugin } from "./plugins.fixtures";
import {
  mcpFormSubtitle,
  mcpServerSubtitle,
  pluginSummary,
  requirementSubtitle,
} from "./plugins";

describe("pluginSummary", () => {
  it("tells admins whether a shared plugin is available in the organization", () => {
    expect(pluginSummary(plugin({ org_enabled: true }), true)).toEqual({
      text: "1 skill · 1 MCP server · Available",
      tone: "success",
    });
    expect(pluginSummary(plugin({ org_enabled: false }), true)).toEqual({
      text: "1 skill · 1 MCP server · Not released",
      tone: "muted",
    });
    expect(pluginSummary(plugin({ published: false }), true).text).toBe(
      "1 skill · 1 MCP server · Unpublished",
    );
  });

  it("shows members and personal plugins only the contents", () => {
    expect(pluginSummary(plugin({ org_enabled: true }), false)).toEqual({
      text: "1 skill · 1 MCP server",
      tone: "muted",
    });
    expect(
      pluginSummary(plugin({ scope: "personal", mcp_servers: [] }), true),
    ).toEqual({ text: "1 skill", tone: "muted" });
  });
});

describe("MCP server subtitles", () => {
  it("sum up a saved command server with its secrets", () => {
    expect(
      mcpServerSubtitle(
        buildPluginMcpServer({
          transport: "stdio",
          command: "npx",
          args: ["-y", "browser-mcp"],
          env: { API_TOKEN: "{{credential.api_token}}", MODE: "fast" },
        }),
      ),
    ).toBe("Command · npx -y browser-mcp · 1 secret");
  });

  it("sum up a saved URL server without secrets", () => {
    expect(
      mcpServerSubtitle(
        buildPluginMcpServer({
          transport: "streamable_http",
          url: "https://mcp.example/v1",
          headers: { Accept: "json" },
        }),
      ),
    ).toBe("Streamable HTTP · https://mcp.example/v1");
  });

  it("sum up a server being edited, trimmed and without empty parts", () => {
    expect(
      mcpFormSubtitle({
        ...emptyMcpForm("command"),
        commandLine: " npx tool ",
      }),
    ).toBe("Command · npx tool");
    expect(mcpFormSubtitle(emptyMcpForm("command"))).toBe("Command");
    expect(
      mcpFormSubtitle({
        ...emptyMcpForm("url"),
        transport: "sse",
        url: " https://mcp.example/sse ",
      }),
    ).toBe("SSE · https://mcp.example/sse");
  });
});

describe("requirementSubtitle", () => {
  const [perWorkspace, bound] = plugin().credential_requirements;

  it("names the credential a requirement is bound to", () => {
    if (!bound) throw new Error("fixture without a bound requirement");
    expect(requirementSubtitle(bound)).toBe("Uses “Browser: API_TOKEN”");
  });

  it("describes an unbound requirement with its type and purpose", () => {
    if (!perWorkspace) throw new Error("fixture without a requirement");
    expect(requirementSubtitle(perWorkspace)).toBe(
      "Required · ENV · Each workspace adds its own",
    );
    expect(
      requirementSubtitle({
        ...perWorkspace,
        required: false,
        credential_type: "file",
        description: "Deploy key",
      }),
    ).toBe("Optional · File · Each workspace adds its own · Deploy key");
  });
});

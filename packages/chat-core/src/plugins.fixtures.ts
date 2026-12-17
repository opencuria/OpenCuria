/**
 * Complete plugin MCP servers for tests;
 * each test overrides what it checks.
 */
import type { PluginMcpServer } from "./plugins";

type McpToolPolicy = PluginMcpServer["tool_policy"];

/** @internal Test fixture. */
export function buildMcpToolPolicy(
  overrides: Partial<McpToolPolicy> = {},
): McpToolPolicy {
  return {
    desktop_kind: "mcp",
    desktop_tools: null,
    exclusive_input: false,
    execution_tools: [],
    exposed_tools: null,
    hidden_tools: [],
    internal_tools: [],
    omit_tools_from: [],
    on_run_end: "",
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildPluginMcpServer(
  overrides: Partial<PluginMcpServer> = {},
): PluginMcpServer {
  return {
    id: "server-1",
    name: "Server",
    slug: "server",
    transport: "stdio",
    command: "",
    args: [],
    cwd: "",
    env: {},
    url: "",
    headers: {},
    auth_type: "none",
    oauth_requirement_key: "",
    resources: {},
    runtime_artifact: null,
    tool_policy: buildMcpToolPolicy(),
    ...overrides,
  };
}

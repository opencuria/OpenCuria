/**
 * Complete plugin MCP servers for tests;
 * each test overrides what it checks.
 */
import type { Plugin, PluginMcpServer } from "./plugins";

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
    shared_browser: false,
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

type PluginSkill = Plugin["skills"][number];

/** @internal Test fixture. */
export function buildPluginSkill(
  overrides: Partial<PluginSkill> = {},
): PluginSkill {
  return {
    id: "skill-1",
    name: "Skill",
    slug: "skill",
    description: "",
    body: "Do it.",
    position: 0,
    license: "",
    compatibility: "",
    metadata: {},
    allowed_tools: "",
    source_url: "",
    files: [],
    ...overrides,
  };
}

/**
 * The plugin fields beyond the core catalog ones (category, settings and
 * setup), empty.
 *
 * @internal Test fixture.
 */
export function pluginExtras(): Pick<
  Plugin,
  | "category"
  | "settings"
  | "has_setup"
  | "setup_script_linux"
  | "setup_script_windows"
  | "setup_timeout_seconds"
> {
  return {
    category: "",
    settings: [],
    has_setup: false,
    setup_script_linux: "",
    setup_script_windows: "",
    setup_timeout_seconds: 900,
  };
}

/**
 * Complete catalog entries and list rows for the workspace chat tests; each
 * test overrides what it checks.
 */
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { AgentConfig } from "@opencuria/chat-core/harnessAgents";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import type { HarnessEngine } from "@opencuria/chat-core/harnessModels";
import type { RecentModelEntry } from "@opencuria/chat-core/recentModels";
import type { components } from "@opencuria/chat-core/generated/openapi";

type RecentModelRow = components["schemas"]["RecentModelOut"];

/** A connected engine offering build and plan. */
export function buildEngine(
  id: HarnessEngine["id"],
  overrides: Partial<HarnessEngine> = {},
): HarnessEngine {
  return {
    id,
    name: id,
    connected: true,
    default_effort: null,
    default_model: null,
    modes: ["build", "plan"],
    ...overrides,
  };
}

/** The defaults of one agent (a mode such as "build"). */
export function buildAgentConfig(
  agent: string,
  overrides: Partial<AgentConfig> = {},
): AgentConfig {
  return {
    agent,
    description: "",
    effort: "",
    effort_strategy: "fixed",
    inherit_model: false,
    mode: "primary",
    model: "",
    ...overrides,
  };
}

/** A recent model as the clients keep it. */
export function buildRecentEntry(
  id: string,
  overrides: Partial<RecentModelEntry> = {},
): RecentModelEntry {
  return { id, effort: "", harnessId: "native", mode: "build", ...overrides };
}

/** The server's row of a model used recently on the native engine. */
export function buildRecentModel(model: string): RecentModelRow {
  return {
    model,
    effort: "",
    harness_id: "native",
    mode: "build",
    last_used_at: "2026-01-01T00:00:00Z",
  };
}

/** A conversation row of the chat list. */
export function buildConversation(
  sessionId: string,
  overrides: Partial<HarnessConversation> = {},
): HarnessConversation {
  return {
    harness_id: "native",
    reasoning_effort: "",
    manual_unread: false,
    needs_attention: false,
    attention_kind: "",
    session_id: sessionId,
    workspace_id: "workspace-1",
    workspace_name: "Workspace",
    title: sessionId,
    status: "idle",
    mode: "build",
    agent_name: "build",
    model: "",
    unread: false,
    updated_at: "2026-01-01T00:00:00Z",
    last_message_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

/** A personal skill the composer offers. */
export function buildSkill(id: string): SelectableSkill {
  return {
    id,
    name: id,
    description: "",
    plugin_id: "plugin-1",
    plugin_name: "Plugin",
    scope: "personal",
  };
}

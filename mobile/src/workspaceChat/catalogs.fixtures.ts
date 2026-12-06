/**
 * Complete catalog entries for the workspace chat tests; each test overrides
 * what it checks.
 */
import type { AgentConfig } from "@opencuria/chat-core/harnessAgents";
import type { HarnessEngine } from "@opencuria/chat-core/harnessModels";
import type { RecentModelUsage } from "@opencuria/client/types/harness";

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

/** A model the account used recently on the native engine. */
export function buildRecentModel(model: string): RecentModelUsage {
  return {
    model,
    effort: "",
    harness_id: "native",
    mode: "build",
    last_used_at: "2026-01-01T00:00:00Z",
  };
}

/**
 * Agent defaults shared by the web and native settings: which agents can be
 * configured, how a subagent inherits its model and effort, and which rows
 * a save has to send.
 */

import type { components } from "./generated/openapi";

export type EffortStrategy =
  | "fixed"
  | "inherit"
  | "lowest"
  | "medium"
  | "highest";

/** Stored defaults of one agent, as returned by `GET /agent-configs/`. */
export type AgentConfig = components["schemas"]["AgentConfigOut"];

export type AgentConfigInput = components["schemas"]["AgentConfigIn"];

export type AgentConfigId =
  | "build"
  | "plan"
  | "general"
  | "explore"
  | "computeruse";

export const CONFIGURABLE_AGENTS: AgentConfigId[] = [
  "build",
  "plan",
  "general",
  "explore",
  "computeruse",
];

export const PRIMARY_AGENTS: AgentConfigId[] = ["build", "plan"];

export const SUBAGENT_IDS: AgentConfigId[] = [
  "general",
  "explore",
  "computeruse",
];

/** Effort choices of a subagent that inherits its parent's model. */
export const INHERITED_EFFORT_OPTIONS: {
  value: EffortStrategy;
  label: string;
}[] = [
  { value: "inherit", label: "Inherit" },
  { value: "lowest", label: "Lowest" },
  { value: "medium", label: "Medium" },
  { value: "highest", label: "Highest" },
];

/** One-line purpose of each configurable agent. */
export const AGENT_HINTS: Record<AgentConfigId, string> = {
  build: "Write and run code.",
  plan: "Plan before making changes.",
  general: "Delegated tasks.",
  explore: "Read-only research.",
  computeruse: "Desktop automation.",
};

const AGENT_DISPLAY_NAMES: Record<string, string> = {
  build: "Build",
  plan: "Plan",
  general: "General",
  explore: "Explore",
  computeruse: "Computer Use",
};

/** Human-readable label for an agent id. */
export function agentDisplayName(agent: string): string {
  return AGENT_DISPLAY_NAMES[agent] ?? agent;
}

/** Editable defaults of one agent; a subagent may inherit its parent's model. */
export interface AgentState {
  model: string;
  effort: string;
  inherit: boolean;
  /** Effort strategy while inheriting. */
  strategy: EffortStrategy;
}

/** The editable state of every configurable agent; unstored subagents inherit. */
export function agentStatesFromConfigs(
  configs: AgentConfig[],
): Record<AgentConfigId, AgentState> {
  const byAgent = new Map(configs.map((config) => [config.agent, config]));
  return Object.fromEntries(
    CONFIGURABLE_AGENTS.map((agent) => {
      const config = byAgent.get(agent);
      return [
        agent,
        {
          model: config?.model ?? "",
          effort: config?.effort ?? "",
          inherit: config?.inherit_model ?? SUBAGENT_IDS.includes(agent),
          strategy:
            config?.effort_strategy && config.effort_strategy !== "fixed"
              ? config.effort_strategy
              : "inherit",
        },
      ];
    }),
  ) as Record<AgentConfigId, AgentState>;
}

/**
 * The rows a save has to send: only agents whose model, effort, inheritance
 * or strategy differ from the stored (or default) configuration.
 */
export function changedAgentConfigs(
  loaded: AgentConfig[],
  states: Record<AgentConfigId, AgentState>,
): AgentConfigInput[] {
  const byAgent = new Map(loaded.map((config) => [config.agent, config]));
  return CONFIGURABLE_AGENTS.map((agent): AgentConfigInput => {
    const current = states[agent];
    const inherit = !PRIMARY_AGENTS.includes(agent) && current.inherit;
    return {
      agent,
      model: inherit ? "" : current.model.trim(),
      effort: inherit ? "" : current.effort.trim(),
      inherit_model: inherit,
      effort_strategy: inherit ? current.strategy : "fixed",
    };
  }).filter((next) => {
    const stored = storedAgentConfig(next.agent, byAgent.get(next.agent));
    return (
      next.model !== stored.model ||
      next.effort !== stored.effort ||
      next.inherit_model !== stored.inherit ||
      next.effort_strategy !== stored.strategy
    );
  });
}

/** The stored configuration of an agent, or its default when none is stored. */
function storedAgentConfig(
  agent: string,
  previous: AgentConfig | undefined,
): { model: string; effort: string; inherit: boolean; strategy: string } {
  const inherit =
    previous?.inherit_model ?? SUBAGENT_IDS.includes(agent as AgentConfigId);
  return {
    model: previous?.model ?? "",
    effort: previous?.effort ?? "",
    inherit,
    strategy: previous?.effort_strategy ?? (inherit ? "inherit" : "fixed"),
  };
}

/** A save is valid when every changed primary agent names a model. */
export function agentConfigsValid(changed: AgentConfigInput[]): boolean {
  return changed.every(
    (config) =>
      !PRIMARY_AGENTS.includes(config.agent as AgentConfigId) ||
      Boolean(config.model),
  );
}

/** Subagent nesting depth: a whole number from 1 to 2147483647, or `null`. */
export function parseMaxDepth(raw: string | number): number | null {
  const text = String(raw).trim();
  const value = Number(text);
  return /^\d+$/.test(text) &&
    Number.isSafeInteger(value) &&
    value >= 1 &&
    value <= 2147483647
    ? value
    : null;
}

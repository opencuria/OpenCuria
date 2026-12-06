import { describe, expect, it } from "vitest";
import {
  agentConfigsValid,
  agentStatesFromConfigs,
  changedAgentConfigs,
  type AgentConfig,
} from "../src/harnessAgents";

describe("agent defaults", () => {
  const stored: AgentConfig[] = [
    {
      agent: "build",
      mode: "primary",
      description: "",
      model: "m1",
      effort: "high",
      inherit_model: false,
      effort_strategy: "fixed",
    },
  ];

  it("sends only rows that differ from the stored or default configuration", () => {
    const states = agentStatesFromConfigs(stored);
    expect(states.general).toMatchObject({
      inherit: true,
      strategy: "inherit",
    });
    expect(changedAgentConfigs(stored, states)).toEqual([
      // Plan has no stored row: an empty model is the default, so nothing changes.
    ]);
    states.general = { ...states.general, strategy: "highest" };
    states.build = { ...states.build, model: "" };
    const changed = changedAgentConfigs(stored, states);
    expect(changed).toEqual([
      {
        agent: "build",
        model: "",
        effort: "high",
        inherit_model: false,
        effort_strategy: "fixed",
      },
      {
        agent: "general",
        model: "",
        effort: "",
        inherit_model: true,
        effort_strategy: "highest",
      },
    ]);
    expect(agentConfigsValid(changed)).toBe(false);
  });
});

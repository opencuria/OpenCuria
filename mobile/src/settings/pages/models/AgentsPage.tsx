import React, { useState } from "react";
import {
  agentConfigsValid,
  agentStatesFromConfigs,
  changedAgentConfigs,
  type AgentConfigId,
  type AgentState,
} from "@opencuria/chat-core/harnessAgents";
import type { ComputerUseConfig } from "@opencuria/client/types/harness";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { loadErrorState } from "../../../ui/formStates";
import { useResource } from "../../resources";
import { autosaveSection } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { useAutosave, type Autosave } from "../../useAutosave";
import {
  computerUseSection,
  computerUseSize,
  computerUseSteps,
  primarySections,
  subagentSections,
  type AgentEditing,
  type AgentStates,
  type ComputerUseForm,
} from "./agentSections";
import { useNativeModels } from "./resources";

/** The fields of the Computer Use form that differ from the stored config. */
function computerUseChanges(
  saved: ComputerUseConfig,
  form: ComputerUseForm,
): Partial<ComputerUseConfig> {
  const changes: Partial<ComputerUseConfig> = {};
  const steps = computerUseSteps(form);
  const size = computerUseSize(form);
  if (steps !== null && steps !== saved.max_steps) changes.max_steps = steps;
  if (size !== null && size !== saved.screenshot_max_dimension)
    changes.screenshot_max_dimension = size;
  if (form.recording !== saved.enable_recording)
    changes.enable_recording = form.recording;
  return changes;
}

function computerUseForm(config: ComputerUseConfig): ComputerUseForm {
  return {
    maxSteps: String(config.max_steps),
    screenshot: String(config.screenshot_max_dimension),
    recording: config.enable_recording,
  };
}

/** The most important state of several autosaves, for one shared footer. */
function combined(autosaves: Autosave[]): Autosave {
  const order = ["error", "invalid", "saving", "waiting", "saved"] as const;
  const status =
    order.find((entry) => autosaves.some((item) => item.status === entry)) ??
    "saved";
  return {
    status,
    error: autosaves.find((item) => item.error)?.error ?? null,
    retry: () => {
      autosaves
        .filter((item) => item.status === "error")
        .forEach((item) => {
          item.retry();
        });
    },
  };
}

/**
 * The agents' models and efforts as edited (the stored ones until the first
 * change), saved automatically; chat catalogs reload afterwards.
 */
function useAgentModels() {
  const { client, resources, onCatalogChanged } = useSettings();
  const configs = useResource(resources, "agent-configs", () =>
    client.harness.listAgentConfigs(),
  );
  const [edited, setStates] = useState<AgentStates | null>(null);
  const states =
    edited ?? (configs.data ? agentStatesFromConfigs(configs.data) : null);
  const changed =
    configs.data && states ? changedAgentConfigs(configs.data, states) : [];
  const autosave = useAutosave(
    states,
    async () => {
      configs.set(await client.harness.saveAgentConfigs(changed));
      onCatalogChanged();
    },
    {
      valid: agentConfigsValid(changed),
      failure: "Failed to save agent models",
    },
  );
  const setAgent = (agent: AgentConfigId, next: Partial<AgentState>) => {
    if (states)
      setStates({ ...states, [agent]: { ...states[agent], ...next } });
  };
  return { configs, states, setAgent, autosave };
}

/** The subagent nesting depth, saved automatically. */
function useSubagentDepth() {
  const { client, resources } = useSettings();
  const depth = useResource(resources, "subagent-config", () =>
    client.agentSettings.getSubagentConfig(),
  );
  const [edited, setMaxDepth] = useState<number | null>(null);
  const maxDepth = edited ?? depth.data?.max_depth ?? null;
  const autosave = useAutosave(
    maxDepth,
    async (value) => {
      depth.set(
        await client.agentSettings.saveSubagentConfig({ max_depth: value }),
      );
    },
    { failure: "Failed to save agent settings" },
  );
  return { depth, maxDepth, setMaxDepth, autosave };
}

/** Computer Use limits and recording; only changed fields are saved. */
function useComputerUseSettings() {
  const { client, resources } = useSettings();
  const config = useResource(resources, "computer-use-config", () =>
    client.agentSettings.getComputerUseConfig(),
  );
  const [edited, setForm] = useState<ComputerUseForm | null>(null);
  const form = edited ?? (config.data ? computerUseForm(config.data) : null);
  const autosave = useAutosave(
    form,
    async (value) => {
      const saved = config.data;
      const changes = saved ? computerUseChanges(saved, value) : {};
      if (!Object.keys(changes).length) return;
      config.set(await client.agentSettings.saveComputerUseConfig(changes));
    },
    {
      valid:
        form !== null &&
        computerUseSteps(form) !== null &&
        computerUseSize(form) !== null,
      failure: "Failed to save Computer Use settings",
    },
  );
  return { config, form, setForm, autosave };
}

/** Every section once all three settings are loaded; none before. */
function agentsSections(
  editing: AgentEditing | null,
  depth: ReturnType<typeof useSubagentDepth>,
  computerUse: ReturnType<typeof useComputerUseSettings>,
  status: Autosave,
): NativeFormSection[] {
  const { maxDepth } = depth;
  const { form } = computerUse;
  if (!editing || maxDepth === null || !form) return [];
  return [
    ...primarySections(editing),
    ...subagentSections(editing, maxDepth, depth.setMaxDepth),
    computerUseSection(editing, form, computerUse.setForm),
    autosaveSection(status),
  ];
}

/**
 * Agents: models and efforts of the primary agents and subagents, the
 * subagent nesting depth and Computer Use limits; everything saves
 * automatically, as in the webapp.
 */
export function AgentsPage(): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const native = useNativeModels();
  const agents = useAgentModels();
  const depth = useSubagentDepth();
  const computerUse = useComputerUseSettings();
  const { states } = agents;
  const editing: AgentEditing | null = states && {
    states,
    catalog: native.data ?? [],
    setAgent: agents.setAgent,
    choose: navigation.choose,
  };
  const sections = agentsSections(
    editing,
    depth,
    computerUse,
    combined([agents.autosave, depth.autosave, computerUse.autosave]),
  );
  const ready = sections.length > 0;

  const resources = [agents.configs, depth.depth, computerUse.config];
  const error = resources.find((resource) => resource.error)?.error ?? null;
  const failure =
    error && !ready
      ? loadErrorState("agent settings", error, () => {
          resources.forEach((resource) => void resource.reload());
        })
      : undefined;
  return (
    <SettingsPage
      title="Agents"
      sections={failure ? [] : sections}
      empty={failure}
      loading={!ready && !error}
      testID="settings-agents"
    />
  );
}

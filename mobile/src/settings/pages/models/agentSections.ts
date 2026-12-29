/** Sections of the Agents page: one per agent, nesting depth and Computer Use. */
import {
  AGENT_HINTS,
  INHERITED_EFFORT_OPTIONS,
  PRIMARY_AGENTS,
  SUBAGENT_IDS,
  agentDisplayName,
  type AgentConfigId,
  type AgentState,
  type EffortStrategy,
} from "@opencuria/chat-core/harnessAgents";
import {
  resolveCatalogModel,
  snapEffort,
  type ProviderModel,
} from "@opencuria/chat-core/harnessModels";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import type { SettingsChoice } from "../../SettingsContext";
import { effortGroups, modelChoice, modelLabel } from "./catalog";

export type AgentStates = Record<AgentConfigId, AgentState>;

/** The Computer Use form as typed; numbers are checked before saving. */
export interface ComputerUseForm {
  maxSteps: string;
  screenshot: string;
  recording: boolean;
}

/** A whole number within the bounds, or `null`. */
function parseBoundedInteger(
  text: string,
  min: number,
  max: number,
): number | null {
  if (!/^\d+$/.test(text.trim())) return null;
  const value = Number(text.trim());
  return value >= min && value <= max ? value : null;
}

/** The step limit (1 to 1000) of a form, `null` when invalid. */
export function computerUseSteps(form: ComputerUseForm): number | null {
  return parseBoundedInteger(form.maxSteps, 1, 1000);
}

/** The screenshot size (320 to 7680 pixels) of a form, `null` when invalid. */
export function computerUseSize(form: ComputerUseForm): number | null {
  return parseBoundedInteger(form.screenshot, 320, 7680);
}

/** How the agent rows read and change the agents. */
export interface AgentEditing {
  states: AgentStates;
  catalog: ProviderModel[];
  setAgent: (agent: AgentConfigId, next: Partial<AgentState>) => void;
  choose: (choice: SettingsChoice) => void;
}

/** Picks a model; a subagent without one inherits its parent's. */
function selectModel(agent: AgentConfigId, editing: AgentEditing) {
  const primary = PRIMARY_AGENTS.includes(agent);
  const state = editing.states[agent];
  return (id: string) => {
    if (!primary && !id.trim()) {
      editing.setAgent(agent, { model: "", effort: "", inherit: true });
      return;
    }
    const next = resolveCatalogModel(editing.catalog, id);
    editing.setAgent(agent, {
      model: id,
      inherit: false,
      effort: next ? snapEffort(next, state.effort) : state.effort,
    });
  };
}

/** The model: a catalog choice, or typed when no catalog is available. */
function modelRow(agent: AgentConfigId, editing: AgentEditing): NativeFormRow {
  const primary = PRIMARY_AGENTS.includes(agent);
  const state = editing.states[agent];
  const inherit = !primary && state.inherit;
  const select = selectModel(agent, editing);
  const { catalog } = editing;
  if (!catalog.length)
    return {
      kind: "text",
      id: `${agent}-model`,
      label: "Model",
      placeholder: primary
        ? "provider/model-id"
        : "Inherit (provider/model-id)",
      value: inherit ? "" : state.model,
      onChange: select,
    };
  return {
    kind: "value",
    id: `${agent}-model`,
    testID: `${agent}-model`,
    label: "Model",
    value: inherit
      ? "Inherit"
      : modelLabel(catalog, state.model, "Select a model"),
    tone: primary && !state.model ? "warning" : "muted",
    onPress: () => {
      editing.choose(
        modelChoice({
          title: `${agentDisplayName(agent)} model`,
          models: catalog,
          value: inherit ? "" : state.model,
          onSelect: select,
          none: primary ? undefined : "Inherit",
        }),
      );
    },
  };
}

/** The effort, or while inheriting how the parent's effort is adapted. */
function effortRow(agent: AgentConfigId, editing: AgentEditing): NativeFormRow {
  const state = editing.states[agent];
  if (!PRIMARY_AGENTS.includes(agent) && state.inherit)
    return {
      kind: "picker",
      id: `${agent}-strategy`,
      label: "Effort",
      value: state.strategy,
      groups: [{ options: INHERITED_EFFORT_OPTIONS }],
      onChange: (value) => {
        editing.setAgent(agent, {
          strategy: (value || "inherit") as EffortStrategy,
        });
      },
    };
  const model = resolveCatalogModel(editing.catalog, state.model);
  return {
    kind: "picker",
    id: `${agent}-effort`,
    label: "Effort",
    value: state.effort,
    disabled: !model?.reasoning_efforts.length,
    groups: effortGroups(model),
    onChange: (effort) => {
      editing.setAgent(agent, { effort });
    },
  };
}

function agentRows(
  agent: AgentConfigId,
  editing: AgentEditing,
): NativeFormRow[] {
  return [modelRow(agent, editing), effortRow(agent, editing)];
}

/** Build and Plan; each needs a model. */
export function primarySections(editing: AgentEditing): NativeFormSection[] {
  return PRIMARY_AGENTS.map((agent) => {
    const chosen = Boolean(editing.states[agent].model.trim());
    return {
      id: agent,
      title: agentDisplayName(agent),
      footer: chosen
        ? AGENT_HINTS[agent]
        : `${AGENT_HINTS[agent]} Select a model.`,
      footerTone: chosen ? "muted" : "warning",
      rows: agentRows(agent, editing),
    };
  });
}

/** The nesting depth, then each subagent except Computer Use. */
export function subagentSections(
  editing: AgentEditing,
  maxDepth: number,
  setMaxDepth: (depth: number) => void,
): NativeFormSection[] {
  return [
    {
      id: "subagents",
      title: "Subagents",
      footer:
        "Main agent is depth 0. Applies to new runs. Subagents inherit the parent's model unless you choose one.",
      rows: [
        {
          kind: "stepper",
          id: "max-depth",
          label: "Maximum nesting depth",
          value: maxDepth,
          min: 1,
          max: 2147483647,
          step: 1,
          format: (value) => String(value),
          onChange: setMaxDepth,
        },
      ],
    },
    ...SUBAGENT_IDS.filter((agent) => agent !== "computeruse").map((agent) => ({
      id: agent,
      title: agentDisplayName(agent),
      footer: AGENT_HINTS[agent],
      rows: agentRows(agent, editing),
    })),
  ];
}

function computerUseFooter(form: ComputerUseForm): string {
  if (computerUseSteps(form) === null)
    return "Enter a step limit from 1 to 1000.";
  if (computerUseSize(form) === null)
    return "Enter a screenshot size from 320 to 7680 pixels.";
  return "Desktop automation. Agents control the workspace desktop; admins can switch it off under Workspace policy.";
}

/** The Computer Use subagent, its limits and recording. */
export function computerUseSection(
  editing: AgentEditing,
  form: ComputerUseForm,
  setForm: (form: ComputerUseForm) => void,
): NativeFormSection {
  const invalid =
    computerUseSteps(form) === null || computerUseSize(form) === null;
  return {
    id: "computeruse",
    title: "Computer Use",
    footer: computerUseFooter(form),
    footerTone: invalid ? "danger" : "muted",
    rows: [
      ...agentRows("computeruse", editing),
      {
        kind: "text",
        id: "max-steps",
        label: "Step limit",
        placeholder: "Step limit (1–1000)",
        keyboard: "number",
        value: form.maxSteps,
        onChange: (maxSteps) => {
          setForm({ ...form, maxSteps });
        },
      },
      {
        kind: "text",
        id: "screenshot-size",
        label: "Maximum screenshot size",
        placeholder: "Pixels (320–7680)",
        keyboard: "number",
        value: form.screenshot,
        onChange: (screenshot) => {
          setForm({ ...form, screenshot });
        },
      },
      {
        kind: "toggle",
        id: "recording",
        label: "Record desktop sessions",
        subtitle: "Save a video of automated desktop activity.",
        value: form.recording,
        onChange: (recording) => {
          setForm({ ...form, recording });
        },
      },
    ],
  };
}

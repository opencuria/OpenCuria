import { describe, expect, it, vi } from "vitest";
import type { AgentState } from "@opencuria/chat-core/harnessAgents";
import type { SettingsChoice } from "../../SettingsContext";
import {
  enterRow,
  pressRow,
  rowIds,
  rowOfKind,
  toggleRow,
} from "../../../ui/formRows.fixtures";
import { catalog } from "./models.fixtures";
import {
  computerUseSection,
  computerUseSize,
  computerUseSteps,
  primarySections,
  subagentSections,
  type AgentEditing,
  type AgentStates,
} from "./agentSections";

const state = (overrides: Partial<AgentState> = {}): AgentState => ({
  model: "",
  effort: "",
  inherit: false,
  strategy: "inherit",
  ...overrides,
});

function editing(states: Partial<AgentStates> = {}, models = catalog) {
  const choices: SettingsChoice[] = [];
  const value: AgentEditing = {
    states: {
      build: state({ model: "openrouter/gpt-mini", effort: "high" }),
      plan: state(),
      general: state({ inherit: true }),
      explore: state({ model: "openrouter/claude-sonnet", effort: "low" }),
      computeruse: state({ inherit: true, strategy: "lowest" }),
      ...states,
    },
    catalog: models,
    setAgent: vi.fn(),
    choose: (choice) => {
      choices.push(choice);
    },
  };
  return { value, choices };
}

describe("primarySections", () => {
  it("asks for a model where Build or Plan has none", () => {
    const [build, plan] = primarySections(editing().value);
    expect(build?.footerTone).toBe("muted");
    expect(plan?.footerTone).toBe("warning");
    expect(plan?.footer).toMatch(/Select a model\.$/);
    expect(rowOfKind(plan?.rows, "plan-model", "value")).toMatchObject({
      value: "Select a model",
      tone: "warning",
    });
    expect(rowOfKind(build?.rows, "build-model", "value")).toMatchObject({
      value: "gpt-mini",
      tone: "muted",
    });
  });

  it("picks a model from the catalog and snaps the effort to it", () => {
    const { value, choices } = editing();
    pressRow(primarySections(value), "build-model");
    expect(choices[0]?.groups[0]?.title).toBe("OpenRouter");
    choices[0]?.onSelect("openrouter/claude-sonnet");
    expect(value.setAgent).toHaveBeenCalledWith("build", {
      model: "openrouter/claude-sonnet",
      inherit: false,
      effort: "high",
    });
    choices[0]?.onSelect("chatgpt/gpt-5");
    expect(value.setAgent).toHaveBeenLastCalledWith("build", {
      model: "chatgpt/gpt-5",
      inherit: false,
      effort: "",
    });
  });

  it("offers the model's efforts and disables the picker for a model without them", () => {
    const { value } = editing({ plan: state({ model: "chatgpt/gpt-5" }) });
    const sections = primarySections(value);
    const effort = rowOfKind(sections, "build-effort", "picker");
    expect(effort.disabled).toBe(false);
    expect(effort.groups[0]?.options.map((option) => option.value)).toEqual([
      "",
      "low",
      "medium",
      "high",
    ]);
    enterRow(sections, "build-effort", "low");
    expect(value.setAgent).toHaveBeenCalledWith("build", { effort: "low" });
    expect(rowOfKind(sections, "plan-effort", "picker").disabled).toBe(true);
  });

  it("lets a model id be typed without a catalog", () => {
    const { value } = editing({}, []);
    const sections = primarySections(value);
    expect(rowOfKind(sections, "plan-model", "text").placeholder).toBe(
      "provider/model-id",
    );
    enterRow(sections, "plan-model", "custom/model");
    expect(value.setAgent).toHaveBeenCalledWith("plan", {
      model: "custom/model",
      inherit: false,
      effort: "",
    });
    enterRow(sections, "build-model", "");
    expect(value.setAgent).toHaveBeenLastCalledWith("build", {
      model: "",
      inherit: false,
      effort: "high",
    });
  });
});

describe("subagentSections", () => {
  it("sets the nesting depth and lists the subagents except Computer Use", () => {
    const setDepth = vi.fn();
    const sections = subagentSections(editing().value, 3, setDepth);
    expect(sections.map((section) => section.id)).toEqual([
      "subagents",
      "general",
      "explore",
    ]);
    const depth = rowOfKind(sections, "max-depth", "stepper");
    expect(depth).toMatchObject({ value: 3, min: 1 });
    depth.onChange(4);
    expect(setDepth).toHaveBeenCalledWith(4);
  });

  it("lets a subagent inherit its parent's model and adapt the effort", () => {
    const { value, choices } = editing();
    const sections = subagentSections(value, 2, vi.fn());
    expect(rowOfKind(sections, "general-model", "value").value).toBe("Inherit");
    enterRow(sections, "general-strategy", "highest");
    enterRow(sections, "general-strategy", "");
    expect(value.setAgent).toHaveBeenNthCalledWith(1, "general", {
      strategy: "highest",
    });
    expect(value.setAgent).toHaveBeenNthCalledWith(2, "general", {
      strategy: "inherit",
    });
    pressRow(sections, "explore-model");
    expect(choices[0]?.groups[0]?.options[0]).toEqual({
      value: "",
      label: "Inherit",
    });
    choices[0]?.onSelect("");
    expect(value.setAgent).toHaveBeenLastCalledWith("explore", {
      model: "",
      effort: "",
      inherit: true,
    });
  });

  it("types an inherited model as empty without a catalog", () => {
    const sections = subagentSections(editing({}, []).value, 2, vi.fn());
    expect(rowOfKind(sections, "general-model", "text")).toMatchObject({
      value: "",
      placeholder: "Inherit (provider/model-id)",
    });
  });
});

describe("Computer Use", () => {
  const form = { maxSteps: "50", screenshot: "1280", recording: false };

  it("checks the step limit and the screenshot size within their bounds", () => {
    expect(computerUseSteps(form)).toBe(50);
    expect(computerUseSteps({ ...form, maxSteps: " 1000 " })).toBe(1000);
    expect(computerUseSteps({ ...form, maxSteps: "0" })).toBeNull();
    expect(computerUseSteps({ ...form, maxSteps: "1001" })).toBeNull();
    expect(computerUseSteps({ ...form, maxSteps: "1.5" })).toBeNull();
    expect(computerUseSize(form)).toBe(1280);
    expect(computerUseSize({ ...form, screenshot: "319" })).toBeNull();
    expect(computerUseSize({ ...form, screenshot: "7680" })).toBe(7680);
    expect(computerUseSize({ ...form, screenshot: "7681" })).toBeNull();
  });

  it("explains an invalid limit in the footer", () => {
    const section = (next: typeof form) =>
      computerUseSection(editing().value, next, vi.fn());
    expect(section(form)).toMatchObject({ footerTone: "muted" });
    expect(section({ ...form, maxSteps: "" })).toMatchObject({
      footer: "Enter a step limit from 1 to 1000.",
      footerTone: "danger",
    });
    expect(section({ ...form, screenshot: "90" })).toMatchObject({
      footer: "Enter a screenshot size from 320 to 7680 pixels.",
      footerTone: "danger",
    });
  });

  it("edits the limits and recording as a new form", () => {
    const setForm = vi.fn();
    const section = computerUseSection(editing().value, form, setForm);
    expect(rowIds(section.rows)).toEqual([
      "computeruse-model",
      "computeruse-strategy",
      "max-steps",
      "screenshot-size",
      "recording",
    ]);
    enterRow(section.rows, "max-steps", "20");
    enterRow(section.rows, "screenshot-size", "800");
    toggleRow(section.rows, "recording", true);
    expect(setForm.mock.calls).toEqual([
      [{ ...form, maxSteps: "20" }],
      [{ ...form, screenshot: "800" }],
      [{ ...form, recording: true }],
    ]);
  });
});

import { describe, expect, it, vi } from "vitest";
import type { SettingsChoice } from "../../SettingsContext";
import {
  enterRow,
  hasRow,
  pressRow,
  rowIds,
  rowOfKind,
} from "../../../ui/formRows.fixtures";
import { account, catalog, model } from "./models.fixtures";
import {
  providersSection,
  smallModelSection,
  voiceSection,
  type DefaultsEditing,
} from "./providerSections";

function editing(models = catalog, small_model = "", small_effort = "") {
  const choices: SettingsChoice[] = [];
  const value: DefaultsEditing = {
    form: {
      small_model,
      small_effort,
      speech_model: "",
      voice_cleanup_model: "",
    },
    edit: vi.fn(),
    catalog: models,
    choose: (choice) => {
      choices.push(choice);
    },
  };
  return { value, choices };
}

describe("providersSection", () => {
  it("links every provider with its accounts and catalog size", () => {
    const section = providersSection(
      [
        account({ provider: "openrouter", label: "Work", is_active: true }),
        account({ id: "b", provider: "chatgpt", is_active: false }),
      ],
      [catalog, [model("openrouter/gpt-mini", "openrouter")]],
      true,
    );
    expect(rowIds(section.rows)).toEqual([
      "provider-openrouter",
      "provider-chatgpt",
      "provider-amazon-bedrock",
      "provider-openai-compatible",
      "provider-claude-agent",
    ]);
    expect(
      rowOfKind(section.rows, "provider-openrouter", "link"),
    ).toMatchObject({
      subtitle: "Work · Personal",
      subtitleTone: "success",
      value: "2 models",
      route: "provider:openrouter",
    });
    expect(rowOfKind(section.rows, "provider-chatgpt", "link")).toMatchObject({
      subtitle: "1 account · None selected",
      subtitleTone: "muted",
      value: "1 models",
    });
    expect(
      rowOfKind(section.rows, "provider-amazon-bedrock", "link").value,
    ).toBeUndefined();
    expect(section.footer).toMatch(/^Manage personal and organization-shared/);
  });

  it("tells members they can use shared accounts", () => {
    expect(providersSection([], [], false).footer).toMatch(
      /^Connect personal accounts or use organization-shared ones/,
    );
  });
});

describe("smallModelSection", () => {
  it("picks the small model and snaps its effort", () => {
    const { value, choices } = editing(catalog, "", "high");
    const section = smallModelSection(value, true);
    expect(rowIds(section.rows)).toEqual(["small-model"]);
    expect(rowOfKind(section.rows, "small-model", "value").value).toBe("None");
    pressRow(section.rows, "small-model");
    expect(choices[0]?.groups[0]?.options[0]).toEqual({
      value: "",
      label: "None",
    });
    choices[0]?.onSelect("openrouter/claude-sonnet");
    choices[0]?.onSelect("");
    choices[0]?.onSelect("custom/model");
    choices[0]?.onSelect("chatgpt/gpt-5");
    expect(vi.mocked(value.edit).mock.calls).toEqual([
      [{ small_model: "openrouter/claude-sonnet", small_effort: "high" }],
      [{ small_model: "", small_effort: "" }],
      [{ small_model: "custom/model", small_effort: "high" }],
      [{ small_model: "chatgpt/gpt-5", small_effort: "" }],
    ]);
  });

  it("offers an effort only for a model that has efforts", () => {
    const withEfforts = smallModelSection(
      editing(catalog, "openrouter/gpt-mini", "low").value,
      true,
    );
    const effort = rowOfKind(withEfforts.rows, "small-effort", "picker");
    expect(effort.value).toBe("low");
    const { value } = editing(catalog, "openrouter/gpt-mini");
    enterRow(smallModelSection(value, true).rows, "small-effort", "medium");
    expect(value.edit).toHaveBeenCalledWith({ small_effort: "medium" });
    expect(
      hasRow(
        smallModelSection(editing(catalog, "chatgpt/gpt-5").value, true).rows,
        "small-effort",
      ),
    ).toBe(false);
  });

  it("warns without a provider and lets the model be typed without a catalog", () => {
    const { value } = editing([]);
    const section = smallModelSection(value, false);
    expect(rowIds(section.rows)).toEqual(["no-provider", "small-model"]);
    enterRow(section.rows, "small-model", "custom/model");
    expect(value.edit).toHaveBeenCalledWith({
      small_model: "custom/model",
      small_effort: "",
    });
  });
});

describe("voiceSection", () => {
  const speech = {
    models: [{ id: "openai/whisper-1", name: "Whisper" }],
    error: null,
    loading: false,
    reload: vi.fn(),
  };

  it("picks speech models from the server and cleanup models from the catalog", () => {
    const { value, choices } = editing();
    const section = voiceSection(value, speech);
    expect(rowOfKind(section.rows, "speech-model", "value").value).toBe(
      "Automatic",
    );
    pressRow(section.rows, "speech-model");
    expect(choices[0]?.groups.map((group) => group.title)).toEqual([
      undefined,
      "openai",
    ]);
    choices[0]?.onSelect("openai/whisper-1");
    pressRow(section.rows, "cleanup-model");
    expect(choices[1]?.groups[0]?.options[0]?.label).toBe(
      "Small model / Build default",
    );
    choices[1]?.onSelect("chatgpt/gpt-5");
    expect(vi.mocked(value.edit).mock.calls).toEqual([
      [{ speech_model: "openai/whisper-1" }],
      [{ voice_cleanup_model: "chatgpt/gpt-5" }],
    ]);
  });

  it("lets a speech model be typed after the list failed to load", () => {
    const { value } = editing();
    const reload = vi.fn();
    const section = voiceSection(value, {
      models: [],
      error: "Offline",
      loading: true,
      reload,
    });
    expect(rowIds(section.rows)).toEqual([
      "speech-models-error",
      "speech-models-retry",
      "speech-model",
      "cleanup-model",
    ]);
    expect(rowOfKind(section.rows, "speech-models-retry", "button").busy).toBe(
      true,
    );
    pressRow(section.rows, "speech-models-retry");
    expect(reload).toHaveBeenCalledOnce();
    enterRow(section.rows, "speech-model", "openai/gpt-4o-transcribe");
    expect(value.edit).toHaveBeenCalledWith({
      speech_model: "openai/gpt-4o-transcribe",
    });
  });
});

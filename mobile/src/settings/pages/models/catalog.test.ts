import { describe, expect, it, vi } from "vitest";
import { catalog, model } from "./models.fixtures";
import { effortGroups, modelChoice, modelLabel } from "./catalog";

describe("modelLabel", () => {
  it("names a catalog model, else shows its raw id or the empty text", () => {
    expect(modelLabel(catalog, "openrouter/gpt-mini", "None")).toBe("gpt-mini");
    expect(modelLabel(catalog, "custom/model", "None")).toBe("custom/model");
    expect(modelLabel(catalog, "  ", "None")).toBe("None");
  });
});

describe("modelChoice", () => {
  it("groups the catalog by provider behind an optional empty choice", () => {
    const onSelect = vi.fn();
    const choice = modelChoice({
      title: "Build model",
      models: [...catalog, model("mystery/x", "")],
      value: "chatgpt/gpt-5",
      onSelect,
      none: "Inherit",
    });
    expect(choice).toMatchObject({
      title: "Build model",
      value: "chatgpt/gpt-5",
      searchPlaceholder: "Search models",
    });
    expect(choice.onSelect).toBe(onSelect);
    expect(choice.groups.map((group) => group.title)).toEqual([
      undefined,
      "OpenRouter",
      "ChatGPT",
      "Other",
    ]);
    expect(choice.groups[0]?.options).toEqual([
      { value: "", label: "Inherit" },
    ]);
    expect(choice.groups[1]?.options[1]).toEqual({
      value: "openrouter/claude-sonnet",
      label: "claude-sonnet",
      subtitle: "openrouter/claude-sonnet",
    });
  });

  it("requires a model without an empty choice and explains an empty catalog", () => {
    const choice = modelChoice({
      title: "Plan model",
      models: [],
      value: "",
      onSelect: vi.fn(),
    });
    expect(choice.groups).toEqual([]);
    expect(choice.emptyText).toBe(
      "No models are available. Connect a provider account first.",
    );
  });
});

describe("effortGroups", () => {
  it("offers the provider default and the model's efforts", () => {
    expect(effortGroups(catalog[0])).toEqual([
      {
        options: [
          { value: "", label: "Provider default" },
          { value: "low", label: "Low" },
          { value: "medium", label: "Medium" },
          { value: "high", label: "High" },
        ],
      },
    ]);
  });

  it("offers only the empty choice without a model", () => {
    expect(effortGroups(undefined, "Inherit")).toEqual([
      { options: [{ value: "", label: "Inherit" }] },
    ]);
  });
});

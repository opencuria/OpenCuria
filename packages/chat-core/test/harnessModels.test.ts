/**
 * Unit tests for OpenRouter catalog helpers.
 */

import { describe, expect, it } from "vitest";
import {
  resolveCatalogModel,
  snapEffort,
  type ProviderModel,
} from "../src/harnessModels";
import { buildProviderModel } from "../src/harnessModels.fixtures";

const withEffort: ProviderModel = buildProviderModel({
  id: "openrouter/think",
  name: "Think",
  provider: "openrouter",
  reasoning_efforts: ["low", "medium", "high"],
  default_effort: "medium",
  supports_tools: true,
  context_length: 128_000,
  max_output_tokens: 16_384,
});

const plain: ProviderModel = buildProviderModel({
  id: "chatgpt/plain",
  name: "Plain",
  provider: "chatgpt",
  supports_tools: true,
});

describe("harnessModels", () => {
  it("snaps unsupported effort to the model default", () => {
    expect(snapEffort(withEffort, "high")).toBe("high");
    expect(snapEffort(withEffort, "max")).toBe("medium");
    expect(snapEffort(plain, "high")).toBe("");
    expect(snapEffort(undefined, "high")).toBe("");
  });

  it("resolves empty model id via the default fallback only", () => {
    const models = [withEffort, plain];
    expect(resolveCatalogModel(models, "", "openrouter/think")?.id).toBe(
      "openrouter/think",
    );
    expect(resolveCatalogModel(models, "chatgpt/plain")?.id).toBe(
      "chatgpt/plain",
    );
    expect(resolveCatalogModel(models, "")).toBeUndefined();
  });
});

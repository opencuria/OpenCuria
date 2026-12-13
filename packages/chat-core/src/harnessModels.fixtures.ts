/**
 * Complete engine catalog models for tests;
 * each test overrides what it checks.
 */
import type { ProviderModel } from "./harnessModels";

/** @internal Test fixture. */
export function buildProviderModel(
  overrides: Partial<ProviderModel> = {},
): ProviderModel {
  return {
    id: "model-1",
    name: "Model",
    provider: "",
    context_length: 0,
    max_output_tokens: 0,
    default_effort: "",
    reasoning_efforts: [],
    supports_tools: false,
    ...overrides,
  };
}

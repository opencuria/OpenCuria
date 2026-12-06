/** Provider models and accounts shared by the model settings page tests. */
import type { ProviderModel } from "@opencuria/chat-core/harnessModels";
import type { ProviderAccount } from "@opencuria/chat-core/providerAccounts";
import { buildProviderAccount } from "@opencuria/chat-core/providerAccounts.fixtures";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";

export const model = (
  id: string,
  provider: string,
  efforts: string[] = [],
): ProviderModel =>
  buildProviderModel({
    id,
    name: id.split("/").at(-1) ?? id,
    provider,
    reasoning_efforts: efforts,
    default_effort: efforts[1] ?? "",
    supports_tools: true,
    context_length: 128000,
    max_output_tokens: 8000,
  });

export const catalog = [
  model("openrouter/gpt-mini", "openrouter", ["low", "medium", "high"]),
  model("openrouter/claude-sonnet", "openrouter", ["low", "high"]),
  model("chatgpt/gpt-5", "chatgpt"),
];

export const account = (
  overrides: Partial<ProviderAccount> = {},
): ProviderAccount =>
  buildProviderAccount({
    id: "acc-1",
    label: "Work",
    api_key_hint: "••••abcd",
    base_url: "https://openrouter.ai/api/v1",
    ...overrides,
  });

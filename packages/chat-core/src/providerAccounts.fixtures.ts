/** Complete provider accounts for tests; each test overrides what it checks. */
import type { ProviderAccount } from "./providerAccounts";

/** @internal Test fixture. */
export function buildProviderAccount(
  overrides: Partial<ProviderAccount> = {},
): ProviderAccount {
  return {
    id: "account-1",
    provider: "openrouter",
    label: "",
    scope: "personal",
    is_active: true,
    connected: true,
    can_manage: true,
    account_id: "",
    api_key_hint: "",
    auth_method: "",
    auth_type: "",
    base_url: "",
    region: "",
    models: [],
    ...overrides,
  };
}

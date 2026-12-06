import { describe, expect, it } from "vitest";
import {
  providerAccountForm,
  providerAccountKeyRequired,
  providerAccountPayload,
  providerAccountShareable,
  PROVIDER_ACCOUNT_PROVIDERS,
  sharedAccountNote,
  unsharePayload,
} from "../src/providerAccounts";
import { buildProviderAccount } from "../src/providerAccounts.fixtures";

describe("provider accounts", () => {
  it("builds provider payloads, shares only for admins and keeps secrets when unsharing", () => {
    const form = {
      ...providerAccountForm("amazon-bedrock"),
      label: " AWS ",
      shared: true,
      bedrockAuthMethod: "bearer" as const,
      bearerToken: "secret",
      region: "",
    };
    const member = providerAccountPayload("amazon-bedrock", form, {
      isAdmin: false,
    });
    expect(member).toEqual({
      payload: {
        label: "AWS",
        shared: false,
        auth_method: "bearer",
        region: "us-east-1",
        bearer_token: "secret",
      },
    });
    const admin = providerAccountPayload("amazon-bedrock", form, {
      isAdmin: true,
    });
    expect(
      "payload" in admin && unsharePayload("amazon-bedrock", admin.payload),
    ).toEqual({
      label: "AWS",
      shared: false,
      auth_method: "bearer",
      region: "us-east-1",
    });
    expect(
      providerAccountPayload(
        "claude-agent",
        {
          ...providerAccountForm("claude-agent"),
          label: "C",
          claudeAuthType: "subscription_token",
        },
        {
          isAdmin: false,
          account: buildProviderAccount({
            connected: true,
            auth_type: "api_token",
          }),
        },
      ),
    ).toEqual({
      error: "Enter a token when changing the authentication type.",
    });
    expect(
      providerAccountPayload(
        "openai-compatible",
        providerAccountForm("openai-compatible"),
        {
          isAdmin: false,
        },
      ),
    ).toEqual({ error: "Account name is required." });
  });

  it("asks for the saved API key again when the base URL changes", () => {
    const account = buildProviderAccount({
      connected: true,
      base_url: "https://models.example/v1/",
      api_key_hint: "…1234",
    });
    const form = {
      ...providerAccountForm(
        "openai-compatible",
        buildProviderAccount({
          label: "Models",
          scope: "personal",
          base_url: account.base_url,
        }),
      ),
    };
    expect(
      providerAccountPayload("openai-compatible", form, {
        isAdmin: false,
        account,
      }),
    ).toMatchObject({ payload: { api_key: "", base_url: account.base_url } });
    const moved = { ...form, baseUrl: "https://other.example/v1" };
    expect(
      providerAccountKeyRequired("openai-compatible", moved, account),
    ).toBe(true);
    expect(
      providerAccountPayload("openai-compatible", moved, {
        isAdmin: false,
        account,
      }),
    ).toEqual({
      error: "Enter the API key again to use it with the new base URL.",
    });
    expect(
      providerAccountPayload(
        "openai-compatible",
        { ...moved, apiKey: "sk-new" },
        { isAdmin: false, account },
      ),
    ).toMatchObject({ payload: { api_key: "sk-new" } });
    expect(
      providerAccountKeyRequired(
        "openrouter",
        { apiKey: "", baseUrl: "" },
        { base_url: "https://openrouter.ai/api/v1", api_key_hint: "…1" },
      ),
    ).toBe(false);
    expect(
      providerAccountKeyRequired(
        "openai-compatible",
        moved,
        buildProviderAccount({ base_url: account.base_url }),
      ),
    ).toBe(false);
  });

  it("keeps workspace-engine secrets personal", () => {
    expect(
      PROVIDER_ACCOUNT_PROVIDERS.filter(
        (provider) => !providerAccountShareable(provider.id),
      ).map((provider) => provider.id),
    ).toEqual(["claude-agent"]);
    expect(sharedAccountNote("chatgpt")).toContain("not with Codex");
    expect(sharedAccountNote("openrouter")).toContain("not with Codex");
    expect(sharedAccountNote("amazon-bedrock")).toBeUndefined();
  });
});

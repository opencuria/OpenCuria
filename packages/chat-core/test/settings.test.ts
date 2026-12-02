import { describe, expect, it } from "vitest";
import { canTogglePlugin } from "../src/plugins";
import {
  agentConfigsValid,
  agentStatesFromConfigs,
  changedAgentConfigs,
  type AgentConfig,
} from "../src/harnessAgents";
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
import {
  imageDefinitionForm,
  imageDefinitionPayload,
  isImageDefinitionFormValid,
} from "../src/imageDefinitionLifecycle";

describe("plugin availability", () => {
  const plugin = { enabled: true, published: true, org_enabled: false };

  it("only releases published, enabled shared plugins but always allows withdrawing", () => {
    expect(canTogglePlugin(plugin)).toBe(true);
    expect(canTogglePlugin({ ...plugin, enabled: false })).toBe(false);
    expect(
      canTogglePlugin({ ...plugin, enabled: false, org_enabled: true }),
    ).toBe(true);
    expect(canTogglePlugin({ ...plugin, scope: "personal" })).toBe(false);
  });
});

describe("agent defaults", () => {
  const stored: AgentConfig[] = [
    {
      agent: "build",
      mode: "primary",
      description: "",
      model: "m1",
      effort: "high",
      inherit_model: false,
      effort_strategy: "fixed",
    },
  ];

  it("sends only rows that differ from the stored or default configuration", () => {
    const states = agentStatesFromConfigs(stored);
    expect(states.general).toMatchObject({
      inherit: true,
      strategy: "inherit",
    });
    expect(changedAgentConfigs(stored, states)).toEqual([
      // Plan has no stored row: an empty model is the default, so nothing changes.
    ]);
    states.general = { ...states.general, strategy: "highest" };
    states.build = { ...states.build, model: "" };
    const changed = changedAgentConfigs(stored, states);
    expect(changed).toEqual([
      {
        agent: "build",
        model: "",
        effort: "high",
        inherit_model: false,
        effort_strategy: "fixed",
      },
      {
        agent: "general",
        model: "",
        effort: "",
        inherit_model: true,
        effort_strategy: "highest",
      },
    ]);
    expect(agentConfigsValid(changed)).toBe(false);
  });
});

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

describe("image definition form", () => {
  it("round-trips a definition and keeps unknown distros as custom", () => {
    const form = imageDefinitionForm({
      name: "Dev",
      base_distro: "debian:12",
      packages: ["git", "curl"],
      env_vars: { A: "1" },
    });
    expect(form).toMatchObject({
      baseDistroPreset: "custom",
      customBaseDistro: "debian:12",
      packages: "git, curl",
      envVars: "A=1",
    });
    expect(isImageDefinitionFormValid({ ...form, envVars: "=x" })).toBe(false);
    // QEMU builds need an Ubuntu cloud image or Windows 11.
    expect(isImageDefinitionFormValid(form)).toBe(false);
    expect(
      isImageDefinitionFormValid({ ...form, customBaseDistro: "ubuntu:25.04" }),
    ).toBe(true);
    expect(imageDefinitionPayload(form)).toEqual({
      name: "Dev",
      description: "",
      base_distro: "debian:12",
      packages: ["git", "curl"],
      env_vars: { A: "1" },
      custom_init_script: "",
    });
  });
});

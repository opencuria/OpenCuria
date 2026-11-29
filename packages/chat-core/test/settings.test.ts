import { describe, expect, it } from "vitest";
import { canTogglePlugin, pluginAvailability } from "../src/plugins";
import { formatMinutesAsDuration } from "../src/workspaceLifecycle";
import {
  agentConfigsValid,
  agentStatesFromConfigs,
  changedAgentConfigs,
  parseMaxDepth,
  type AgentConfig,
} from "../src/harnessAgents";
import {
  chatGptOAuthOutcome,
  providerAccountForm,
  providerAccountKeyRequired,
  providerAccountPayload,
  providerAccountShareable,
  providerAccountsSummary,
  PROVIDER_ACCOUNT_PROVIDERS,
  sharedAccountNote,
  unsharePayload,
} from "../src/providerAccounts";
import {
  BASE_DISTRO_PRESETS,
  baseDistroLabel,
  guestOsForDistro,
  guestOsLabel,
  imageDefinitionForm,
  imageOsBadge,
  imageDefinitionPayload,
  isBaseDistroSupported,
  isImageDefinitionFormValid,
  recipeFieldHints,
} from "../src/imageDefinitionLifecycle";

describe("workspace policy durations", () => {
  it("formats the inactivity timeout compactly", () => {
    expect(formatMinutesAsDuration(null)).toBe("Disabled");
    expect(formatMinutesAsDuration(30)).toBe("30 min");
    expect(formatMinutesAsDuration(240)).toBe("4h");
    expect(formatMinutesAsDuration(2880)).toBe("2d");
    expect(formatMinutesAsDuration(90)).toBe("1h 30m");
  });
});

describe("plugin availability", () => {
  const plugin = { enabled: true, published: true, org_enabled: false };

  it("labels unpublished, released and unreleased plugins", () => {
    expect(pluginAvailability(plugin)).toBe("Not released");
    expect(pluginAvailability({ ...plugin, org_enabled: true })).toBe(
      "Available",
    );
    expect(pluginAvailability({ ...plugin, published: false })).toBe(
      "Unpublished",
    );
    expect(pluginAvailability({ ...plugin, scope: "personal" })).toBe(
      "Available",
    );
  });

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

  it("parses the nesting depth strictly", () => {
    expect(parseMaxDepth("3")).toBe(3);
    expect(parseMaxDepth("0")).toBeNull();
    expect(parseMaxDepth("1.5")).toBeNull();
    expect(parseMaxDepth("2147483648")).toBeNull();
  });
});

describe("provider accounts", () => {
  it("summarizes a provider's accounts", () => {
    const openrouter = PROVIDER_ACCOUNT_PROVIDERS[0]!;
    expect(providerAccountsSummary(openrouter, [])).toBe(
      openrouter.description,
    );
    expect(
      providerAccountsSummary(openrouter, [
        { label: "A", scope: "personal", is_active: false },
        { label: "B", scope: "organization", is_active: false },
      ]),
    ).toBe("2 accounts · None selected");
    expect(
      providerAccountsSummary(openrouter, [
        { label: "Team", scope: "organization", is_active: true },
      ]),
    ).toBe("Team · Shared");
  });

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
          account: { connected: true, auth_type: "api_token" },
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
    const account = {
      connected: true,
      base_url: "https://models.example/v1/",
      api_key_hint: "…1234",
    };
    const form = {
      ...providerAccountForm("openai-compatible", {
        label: "Models",
        scope: "personal",
        base_url: account.base_url,
      }),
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
      providerAccountKeyRequired("openai-compatible", moved, {
        base_url: account.base_url,
      }),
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

  it("maps device login statuses", () => {
    expect(chatGptOAuthOutcome("pending")).toBe("pending");
    expect(chatGptOAuthOutcome("no_flow")).toEqual({
      error: "The authorization code expired. Start a new connection.",
    });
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

  it("offers Ubuntu and Windows 11 editions with OS-specific hints", () => {
    expect(BASE_DISTRO_PRESETS.map(baseDistroLabel)).toEqual([
      "Ubuntu 22.04",
      "Ubuntu 24.04",
      "Windows 11 Pro",
      "Windows 11 Enterprise",
      "Windows 11 Education",
      "Windows 11 Pro Education",
      "Windows 11 Pro for Workstations",
    ]);
    expect(BASE_DISTRO_PRESETS.every(isBaseDistroSupported)).toBe(true);
    expect(isBaseDistroSupported(" Windows:11-Pro ")).toBe(true);
    expect(isBaseDistroSupported("windows:10")).toBe(false);
    expect(guestOsForDistro("windows:11-enterprise")).toBe("windows");
    expect(guestOsForDistro("ubuntu:24.04")).toBe("linux");
    expect(guestOsForDistro("windows:10")).toBe("linux");
    expect(guestOsLabel("windows")).toBe("Windows");
    expect(guestOsLabel(undefined)).toBe("Linux");
    expect(imageOsBadge("windows")).toBe("Windows");
    expect(imageOsBadge("linux")).toBeNull();
    expect(recipeFieldHints("windows:11")).toMatchObject({
      packages: "Git.Git, Python.Python.3.12",
      initScript: "# PowerShell",
    });
    expect(recipeFieldHints("ubuntu:24.04").initScript).toBe("#!/bin/bash");

    const form = imageDefinitionForm({
      name: "Win",
      base_distro: "windows:11",
    });
    expect(form.baseDistroPreset).toBe("windows:11");
    expect(isImageDefinitionFormValid(form)).toBe(true);
    expect(imageDefinitionPayload(form).base_distro).toBe("windows:11");
  });
});

import { describe, expect, it, vi } from "vitest";
import { providerAccountForm } from "@opencuria/chat-core/providerAccounts";
import { buildProviderAccount } from "@opencuria/chat-core/providerAccounts.fixtures";
import { enterRow, rowIds, rowOfKind } from "../../../ui/formRows.fixtures";
import { credentialFooter, credentialRows } from "./accountCredentials";

describe("credentialRows", () => {
  it("asks OpenRouter for a key and a base URL, hinting at a saved key", () => {
    const edit = vi.fn();
    const account = buildProviderAccount({ api_key_hint: "••abcd" });
    const rows = credentialRows("openrouter", {
      form: providerAccountForm("openrouter", account),
      account,
      edit,
    });
    expect(rowIds(rows)).toEqual(["api-key", "base-url"]);
    expect(rowOfKind(rows, "api-key", "text")).toMatchObject({
      secure: true,
      placeholder: "Saved key (••abcd)",
    });
    expect(rowOfKind(rows, "base-url", "text").placeholder).toBe(
      "https://openrouter.ai/api/v1",
    );
    enterRow(rows, "api-key", "sk-or-1");
    enterRow(rows, "base-url", "https://proxy/v1");
    expect(edit.mock.calls).toEqual([
      [{ apiKey: "sk-or-1" }],
      [{ baseUrl: "https://proxy/v1" }],
    ]);
  });

  it("asks an OpenAI-compatible server for its URL, an optional key and models", () => {
    const edit = vi.fn();
    const rows = credentialRows("openai-compatible", {
      form: providerAccountForm("openai-compatible"),
      account: null,
      edit,
    });
    expect(rowIds(rows)).toEqual(["base-url", "api-key", "models"]);
    expect(rowOfKind(rows, "api-key", "text").placeholder).toBe(
      "Optional API key",
    );
    enterRow(rows, "models", "a\nb");
    expect(edit).toHaveBeenCalledWith({ modelsText: "a\nb" });
  });

  it("switches Bedrock between access keys and a bearer token", () => {
    const edit = vi.fn();
    const form = providerAccountForm("amazon-bedrock");
    const keys = credentialRows("amazon-bedrock", {
      form,
      account: null,
      edit,
    });
    expect(rowIds(keys)).toEqual([
      "bedrock-auth",
      "access-key-id",
      "secret-access-key",
      "session-token",
      "region",
    ]);
    expect(rowOfKind(keys, "access-key-id", "text").placeholder).toBe("AKIA…");
    enterRow(keys, "bedrock-auth", "bearer");
    enterRow(keys, "access-key-id", "AKIA1");
    enterRow(keys, "region", "eu-west-1");
    expect(edit.mock.calls).toEqual([
      [{ bedrockAuthMethod: "bearer" }],
      [{ accessKeyId: "AKIA1" }],
      [{ region: "eu-west-1" }],
    ]);
    const saved = buildProviderAccount({ provider: "amazon-bedrock" });
    const bearer = credentialRows("amazon-bedrock", {
      form: { ...form, bedrockAuthMethod: "bearer" },
      account: saved,
      edit,
    });
    expect(rowIds(bearer)).toEqual(["bedrock-auth", "bearer-token", "region"]);
    expect(rowOfKind(bearer, "bearer-token", "text").placeholder).toBe(
      "Leave blank to keep existing",
    );
  });

  it("keeps a connected Claude token only for the same kind of token", () => {
    const edit = vi.fn();
    const account = buildProviderAccount({
      provider: "claude-agent",
      connected: true,
      auth_type: "api_token",
    });
    const form = providerAccountForm("claude-agent", account);
    const same = credentialRows("claude-agent", { form, account, edit });
    expect(rowOfKind(same, "claude-token", "text")).toMatchObject({
      label: "Anthropic API token",
      placeholder: "Leave blank to keep existing token",
    });
    const other = credentialRows("claude-agent", {
      form: { ...form, claudeAuthType: "subscription_token" },
      account,
      edit,
    });
    expect(rowOfKind(other, "claude-token", "text")).toMatchObject({
      label: "Anthropic subscription token",
      placeholder: "Paste your Anthropic token",
    });
    enterRow(other, "claude-token", "tok");
    expect(edit).toHaveBeenCalledWith({ claudeToken: "tok" });
  });

  it("has no credential rows for a provider that signs in elsewhere", () => {
    expect(
      credentialRows("chatgpt", {
        form: providerAccountForm("chatgpt"),
        account: null,
        edit: vi.fn(),
      }),
    ).toEqual([]);
  });
});

describe("credentialFooter", () => {
  const account = buildProviderAccount({
    api_key_hint: "••abcd",
    base_url: "https://openrouter.ai/api/v1",
  });

  it("asks for the key again when the base URL changes", () => {
    const form = providerAccountForm("openrouter", account);
    expect(credentialFooter("openrouter", form, account)).toBe(
      "Leave the API key blank to keep the saved key.",
    );
    expect(
      credentialFooter(
        "openrouter",
        { ...form, baseUrl: "https://proxy/v1" },
        account,
      ),
    ).toBe("Enter the API key again to use it with the new base URL.");
  });

  it("names Anthropic's terms for Claude and nothing for others", () => {
    const form = providerAccountForm("claude-agent");
    expect(credentialFooter("claude-agent", form, null)).toBe(
      "Token usage follows Anthropic's terms.",
    );
    expect(credentialFooter("amazon-bedrock", form, null)).toBeUndefined();
  });
});

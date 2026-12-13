/** The credential fields of a provider account, per provider. */
import {
  DEFAULT_OPENROUTER_BASE_URL,
  providerAccountKeyRequired,
  type ProviderAccount,
  type ProviderAccountForm,
  type ProviderAccountInfo,
} from "@opencuria/chat-core/providerAccounts";
import type { NativeFormRow } from "../../../ui/NativeForm.types";

const KEEP_SECRET = "Leave blank to keep existing";

type Provider = ProviderAccountInfo["id"];
type Edit = (next: Partial<ProviderAccountForm>) => void;

/** What the rows of one provider read and change. */
interface CredentialContext {
  form: ProviderAccountForm;
  account: ProviderAccount | null;
  edit: Edit;
}

/** A secret text field of the form, never shown once saved. */
function secret(
  field:
    | "apiKey"
    | "bearerToken"
    | "secretAccessKey"
    | "sessionToken"
    | "claudeToken",
  row: { id: string; label: string; placeholder: string },
  { form, edit }: CredentialContext,
): NativeFormRow {
  return {
    kind: "text",
    ...row,
    value: form[field],
    secure: true,
    onChange: (value) => {
      const next: Partial<ProviderAccountForm> = {};
      next[field] = value;
      edit(next);
    },
  };
}

function baseUrlRow(
  { form, edit }: CredentialContext,
  placeholder: string,
): NativeFormRow {
  return {
    kind: "text",
    id: "base-url",
    label: "Base URL",
    keyboard: "url",
    placeholder,
    value: form.baseUrl,
    onChange: (baseUrl) => {
      edit({ baseUrl });
    },
  };
}

function savedKey(account: ProviderAccount | null): string | null {
  return account?.api_key_hint ? `Saved key (${account.api_key_hint})` : null;
}

function openRouterRows(context: CredentialContext): NativeFormRow[] {
  return [
    secret(
      "apiKey",
      {
        id: "api-key",
        label: "API key",
        placeholder: savedKey(context.account) ?? "sk-or-…",
      },
      context,
    ),
    baseUrlRow(context, DEFAULT_OPENROUTER_BASE_URL),
  ];
}

function compatibleRows(context: CredentialContext): NativeFormRow[] {
  const { form, edit } = context;
  return [
    baseUrlRow(context, "https://my-host:8000/v1"),
    secret(
      "apiKey",
      {
        id: "api-key",
        label: "API key (optional)",
        placeholder: savedKey(context.account) ?? "Optional API key",
      },
      context,
    ),
    {
      kind: "text",
      id: "models",
      label: "Models",
      placeholder: "Model ids, one per line",
      multiline: true,
      monospace: true,
      lines: [3, 8],
      value: form.modelsText,
      onChange: (modelsText) => {
        edit({ modelsText });
      },
    },
  ];
}

/** Access keys (with an optional session token) or a bearer token. */
function bedrockKeyRows(context: CredentialContext): NativeFormRow[] {
  const { form, account, edit } = context;
  const hint = (empty: string) => (account ? KEEP_SECRET : empty);
  if (form.bedrockAuthMethod === "bearer")
    return [
      secret(
        "bearerToken",
        {
          id: "bearer-token",
          label: "Bearer token",
          placeholder: hint("Bearer token"),
        },
        context,
      ),
    ];
  return [
    {
      kind: "text",
      id: "access-key-id",
      label: "Access key ID",
      placeholder: hint("AKIA…"),
      value: form.accessKeyId,
      onChange: (accessKeyId: string) => {
        edit({ accessKeyId });
      },
    },
    secret(
      "secretAccessKey",
      {
        id: "secret-access-key",
        label: "Secret access key",
        placeholder: hint("Secret access key"),
      },
      context,
    ),
    secret(
      "sessionToken",
      {
        id: "session-token",
        label: "Session token (optional)",
        placeholder: hint("Session token (optional)"),
      },
      context,
    ),
  ];
}

function bedrockRows(context: CredentialContext): NativeFormRow[] {
  const { form, edit } = context;
  return [
    {
      kind: "segmented",
      id: "bedrock-auth",
      label: "Authentication",
      value: form.bedrockAuthMethod,
      options: [
        { value: "access_keys", label: "Access keys" },
        { value: "bearer", label: "Bearer token" },
      ],
      onChange: (value) => {
        edit({ bedrockAuthMethod: value as "access_keys" | "bearer" });
      },
    },
    ...bedrockKeyRows(context),
    {
      kind: "text",
      id: "region",
      label: "Region",
      placeholder: "us-east-1",
      value: form.region,
      onChange: (region) => {
        edit({ region });
      },
    },
  ];
}

function claudeRows(context: CredentialContext): NativeFormRow[] {
  const { form, account, edit } = context;
  const keep = account?.connected && account.auth_type === form.claudeAuthType;
  const subscription = form.claudeAuthType === "subscription_token";
  return [
    {
      kind: "segmented",
      id: "claude-auth",
      label: "Anthropic authentication",
      value: form.claudeAuthType,
      options: [
        { value: "api_token", label: "API token" },
        { value: "subscription_token", label: "Subscription token" },
      ],
      onChange: (value) => {
        edit({ claudeAuthType: value as "api_token" | "subscription_token" });
      },
    },
    secret(
      "claudeToken",
      {
        id: "claude-token",
        label: subscription
          ? "Anthropic subscription token"
          : "Anthropic API token",
        placeholder: keep
          ? "Leave blank to keep existing token"
          : "Paste your Anthropic token",
      },
      context,
    ),
  ];
}

const CREDENTIAL_ROWS: Partial<
  Record<Provider, (context: CredentialContext) => NativeFormRow[]>
> = {
  openrouter: openRouterRows,
  "openai-compatible": compatibleRows,
  "amazon-bedrock": bedrockRows,
  "claude-agent": claudeRows,
};

/** The credential rows of one provider's account form. */
export function credentialRows(
  provider: Provider,
  context: CredentialContext,
): NativeFormRow[] {
  return CREDENTIAL_ROWS[provider]?.(context) ?? [];
}

/** Footer of the credential section. */
export function credentialFooter(
  provider: Provider,
  form: ProviderAccountForm,
  account: ProviderAccount | null,
): string | undefined {
  switch (provider) {
    case "openrouter":
    case "openai-compatible":
      return providerAccountKeyRequired(provider, form, account)
        ? "Enter the API key again to use it with the new base URL."
        : "Leave the API key blank to keep the saved key.";
    case "claude-agent":
      return "Token usage follows Anthropic's terms.";
    default:
      return undefined;
  }
}

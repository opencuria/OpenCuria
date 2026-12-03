/**
 * Model provider accounts shared by the web and native settings: provider
 * metadata, the editable account form, its payload and the ChatGPT device
 * login outcomes. Secrets are never prefilled; blank secrets keep the
 * stored values on update.
 */

import type { components } from "./generated/openapi";

type Schemas = components["schemas"];

/** Providers with named accounts; `claude-agent` runs the Claude engine. */
export type ProviderAccountProvider = Schemas["ProviderAccountOut"]["provider"];

/** Account metadata visible to the caller; secrets are never included. */
export type ProviderAccount = Schemas["ProviderAccountOut"];

/** Create/update body; empty secrets keep the stored values on update. */
export type ProviderAccountInput = Schemas["ProviderAccountIn"];

/** Device login state; `no_flow` when the server no longer knows the flow. */
export type ChatGptOAuthStatus = Omit<
  Schemas["ChatGPTOAuthStatusOut"],
  "status"
> & { status: Schemas["ChatGPTOAuthStatusOut"]["status"] | "no_flow" };

export interface ProviderAccountInfo {
  id: ProviderAccountProvider;
  name: string;
  /** Shown on the provider row while it has no accounts. */
  description: string;
  /** Catalog `provider` of this provider's models, for model counts. */
  catalogProvider: string;
}

/** Providers in settings order. */
export const PROVIDER_ACCOUNT_PROVIDERS: ProviderAccountInfo[] = [
  {
    id: "openrouter",
    name: "OpenRouter",
    description: "Route requests through OpenRouter with your API key.",
    catalogProvider: "openrouter",
  },
  {
    id: "chatgpt",
    name: "OpenAI ChatGPT",
    description: "Use your ChatGPT Plus or Pro subscription via device login.",
    catalogProvider: "chatgpt",
  },
  {
    id: "amazon-bedrock",
    name: "Amazon Bedrock",
    description:
      "Connect AWS credentials or a bearer token for Bedrock models.",
    catalogProvider: "amazon-bedrock",
  },
  {
    id: "openai-compatible",
    name: "OpenAI Compatible",
    description:
      "Custom OpenAI-compatible endpoint for self-hosted models (e.g. HuggingFace UI-TARS).",
    catalogProvider: "openai-compatible",
  },
  {
    id: "claude-agent",
    name: "Claude Agent",
    description:
      "Run the Claude Agent harness in your workspace with your own Anthropic account.",
    catalogProvider: "claude",
  },
];

/**
 * Whether admins may share this provider's accounts. Claude Agent tokens run
 * inside each member's workspace, where any process can read them, so these
 * accounts stay personal. Org-shared secrets never leave the server.
 */
export function providerAccountShareable(
  provider: ProviderAccountProvider,
): boolean {
  return provider !== "claude-agent";
}

/** Shown while sharing an account Codex could otherwise use. */
export function sharedAccountNote(
  provider: ProviderAccountProvider,
): string | undefined {
  return provider === "chatgpt" || provider === "openrouter"
    ? "Shared accounts work with the OpenCuria engine, not with Codex."
    : undefined;
}

export const DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1";
const DEFAULT_BEDROCK_REGION = "us-east-1";

/** Metadata of one provider, if it is known. */
export function providerAccountInfo(
  id: string | null | undefined,
): ProviderAccountInfo | undefined {
  return PROVIDER_ACCOUNT_PROVIDERS.find((entry) => entry.id === id);
}

/**
 * How a provider row describes its accounts: the description without
 * accounts, "2 accounts · None selected", or the active account and scope.
 */
export function providerAccountsSummary(
  provider: ProviderAccountInfo,
  accounts: Pick<ProviderAccount, "label" | "scope" | "is_active">[],
): string {
  if (!accounts.length) return provider.description;
  const active = accounts.find((account) => account.is_active);
  if (!active)
    return `${String(accounts.length)} ${accounts.length === 1 ? "account" : "accounts"} · None selected`;
  return `${active.label} · ${active.scope === "organization" ? "Shared" : "Personal"}`;
}

/** Distinct catalog models of a provider across the engine catalogs. */
export function providerModelCount(
  provider: ProviderAccountInfo,
  catalogs: { id: string; provider?: string }[][],
): number {
  const ids = new Set<string>();
  for (const catalog of catalogs)
    for (const model of catalog)
      if (model.provider === provider.catalogProvider) ids.add(model.id);
  return ids.size;
}

/** Model ids from one-per-line text: trimmed, without blanks or duplicates. */
function parseModelList(text: string): string[] {
  return [
    ...new Set(
      text
        .split("\n")
        .map((value) => value.trim())
        .filter(Boolean),
    ),
  ];
}

/** The editable fields of every provider; only the provider's own are sent. */
export interface ProviderAccountForm {
  label: string;
  shared: boolean;
  /** OpenRouter and OpenAI-compatible. */
  apiKey: string;
  baseUrl: string;
  /** OpenAI-compatible model ids, one per line. */
  modelsText: string;
  bedrockAuthMethod: "access_keys" | "bearer";
  region: string;
  accessKeyId: string;
  secretAccessKey: string;
  sessionToken: string;
  bearerToken: string;
  claudeAuthType: "api_token" | "subscription_token";
  claudeToken: string;
}

/** The non-secret account fields a form starts from. */
type ProviderAccountFormSource = Pick<
  ProviderAccount,
  | "label"
  | "scope"
  | "base_url"
  | "models"
  | "auth_method"
  | "region"
  | "auth_type"
>;

/** A blank form for a new account, or an existing account's non-secret fields. */
export function providerAccountForm(
  provider: ProviderAccountProvider,
  account: ProviderAccountFormSource | null = null,
): ProviderAccountForm {
  const defaultBaseUrl =
    provider === "openrouter" ? DEFAULT_OPENROUTER_BASE_URL : "";
  const blank: ProviderAccountForm = {
    label: "",
    shared: false,
    apiKey: "",
    baseUrl: defaultBaseUrl,
    modelsText: "",
    bedrockAuthMethod: "access_keys",
    region: DEFAULT_BEDROCK_REGION,
    accessKeyId: "",
    secretAccessKey: "",
    sessionToken: "",
    bearerToken: "",
    claudeAuthType: "api_token",
    claudeToken: "",
  };
  if (!account) return blank;
  return {
    ...blank,
    label: account.label,
    shared: account.scope === "organization",
    baseUrl: account.base_url || defaultBaseUrl,
    modelsText: account.models.join("\n"),
    bedrockAuthMethod:
      account.auth_method === "bearer" ? "bearer" : "access_keys",
    region: account.region || DEFAULT_BEDROCK_REGION,
    claudeAuthType:
      account.auth_type === "subscription_token"
        ? "subscription_token"
        : "api_token",
  };
}

function normalizedBaseUrl(value: string | undefined): string {
  return (value ?? "").trim().replace(/\/+$/, "");
}

/**
 * Whether the edited account's saved API key must be entered again: the
 * server never sends a stored key to a new base URL.
 */
export function providerAccountKeyRequired(
  provider: ProviderAccountProvider,
  form: Pick<ProviderAccountForm, "apiKey" | "baseUrl">,
  account:
    | Pick<ProviderAccount, "base_url" | "api_key_hint">
    | null
    | undefined,
): boolean {
  if (provider !== "openrouter" && provider !== "openai-compatible")
    return false;
  if (!account?.api_key_hint || form.apiKey.trim()) return false;
  const baseUrl =
    form.baseUrl.trim() ||
    (provider === "openrouter" ? DEFAULT_OPENROUTER_BASE_URL : "");
  return normalizedBaseUrl(baseUrl) !== normalizedBaseUrl(account.base_url);
}

/**
 * The create or update body for a provider's form, or the reason it cannot
 * be saved. Only admins can share; `account` is the account being edited.
 */
export function providerAccountPayload(
  provider: ProviderAccountProvider,
  form: ProviderAccountForm,
  options: {
    isAdmin: boolean;
    account?: Pick<
      ProviderAccount,
      "connected" | "auth_type" | "base_url" | "api_key_hint"
    > | null;
  },
): { payload: ProviderAccountInput } | { error: string } {
  const base: ProviderAccountInput = {
    label: form.label.trim(),
    shared: options.isAdmin && form.shared,
  };
  if (!base.label) return { error: "Account name is required." };
  if (provider === "openai-compatible" && !form.baseUrl.trim())
    return { error: "Base URL is required." };
  if (providerAccountKeyRequired(provider, form, options.account))
    return {
      error: "Enter the API key again to use it with the new base URL.",
    };
  return PROVIDER_PAYLOADS[provider](base, form, options.account);
}

type PayloadResult = { payload: ProviderAccountInput } | { error: string };

/** The edited account as far as the payload rules read it. */
type EditedAccount =
  | Pick<
      ProviderAccount,
      "connected" | "auth_type" | "base_url" | "api_key_hint"
    >
  | null
  | undefined;

type ProviderPayload = (
  base: ProviderAccountInput,
  form: ProviderAccountForm,
  account: EditedAccount,
) => PayloadResult;

const PROVIDER_PAYLOADS: Record<ProviderAccountProvider, ProviderPayload> = {
  openrouter: (base, form) => ({
    payload: {
      ...base,
      api_key: form.apiKey,
      base_url: form.baseUrl.trim() || DEFAULT_OPENROUTER_BASE_URL,
    },
  }),
  "openai-compatible": (base, form) => ({
    payload: {
      ...base,
      api_key: form.apiKey,
      base_url: form.baseUrl.trim(),
      models: parseModelList(form.modelsText),
    },
  }),
  "amazon-bedrock": (base, form) => ({ payload: bedrockPayload(base, form) }),
  "claude-agent": claudePayload,
  chatgpt: (base) => ({ payload: base }),
};

function bedrockPayload(
  base: ProviderAccountInput,
  form: ProviderAccountForm,
): ProviderAccountInput {
  const region = form.region.trim() || DEFAULT_BEDROCK_REGION;
  return form.bedrockAuthMethod === "bearer"
    ? { ...base, auth_method: "bearer", region, bearer_token: form.bearerToken }
    : {
        ...base,
        auth_method: "access_keys",
        region,
        access_key_id: form.accessKeyId,
        secret_access_key: form.secretAccessKey,
        session_token: form.sessionToken,
      };
}

/** A token connects the account; changing the authentication type needs one. */
function claudePayload(
  base: ProviderAccountInput,
  form: ProviderAccountForm,
  account: EditedAccount,
): PayloadResult {
  const token = form.claudeToken.trim();
  if (!account?.connected && !token)
    return { error: "Enter an Anthropic token to connect this account." };
  if (account?.connected && account.auth_type !== form.claudeAuthType && !token)
    return { error: "Enter a token when changing the authentication type." };
  return { payload: { ...base, auth_type: form.claudeAuthType, token } };
}

/**
 * Unsharing moves an organization account to the acting admin: the body
 * keeps the settings but sends no secrets, so the stored ones are kept.
 */
export function unsharePayload(
  provider: ProviderAccountProvider,
  payload: ProviderAccountInput,
): ProviderAccountInput {
  const next: ProviderAccountInput = { ...payload, shared: false };
  if (provider === "openrouter" || provider === "openai-compatible")
    next.api_key = "";
  if (provider === "amazon-bedrock") {
    delete next.access_key_id;
    delete next.secret_access_key;
    delete next.session_token;
    delete next.bearer_token;
  }
  if (provider === "claude-agent") next.token = "";
  return next;
}

/**
 * What a ChatGPT device-login status means: keep polling, connected, back
 * to the Connect button (cancelled), or a message to show.
 */
export function chatGptOAuthOutcome(
  status: ChatGptOAuthStatus["status"],
): "pending" | "connected" | "cancelled" | { error: string } {
  switch (status) {
    case "pending":
    case "connected":
    case "cancelled":
      return status;
    case "denied":
      return { error: "Authorization was denied. Try again when ready." };
    default:
      return {
        error: "The authorization code expired. Start a new connection.",
      };
  }
}

/** Credentials and OpenCuria API keys; secrets never leave the server. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

/** Credential metadata only; secrets never leave the server. */
export type Credential = Schemas["CredentialOut"];

export type CredentialCreateInput = Schemas["CredentialCreateIn"];

/** Only changed fields; an empty value keeps the stored secret. */
export type CredentialUpdateInput = Schemas["CredentialUpdateIn"];

export type CredentialServiceCreateInput = Schemas["CredentialServiceCreateIn"];

/** One use of a website login by an agent; never its values. */
export type CredentialUsage = Schemas["CredentialUsageOut"];

export type ApiKeyPermission = Schemas["APIKeyPermissionOut"];

/** An API key's metadata; the secret is only returned once on creation. */
export type ApiKey = Schemas["APIKeyOut"];

export type ApiKeyCreated = Schemas["APIKeyCreatedOut"];

export type ApiKeyCreateInput = Schemas["APIKeyCreateIn"];

/** A started MCP OAuth flow: where the browser authorizes it. */
export type OAuthConnectResult = Schemas["OAuthConnectOut"];

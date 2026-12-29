import { slugify } from "@opencuria/chat-core/pluginForms";
import type { CredentialService } from "@opencuria/chat-core/plugins";
import type { CredentialServiceCreateInput } from "@opencuria/client/types/credentials";

export type CredentialServiceType =
  CredentialServiceCreateInput["credential_type"];

export const SERVICE_TYPES: {
  value: CredentialServiceType;
  label: string;
}[] = [
  { value: "env", label: "Environment variable" },
  { value: "file", label: "Credential file" },
  { value: "ssh_key", label: "SSH key pair" },
  { value: "mcp_oauth", label: "MCP OAuth" },
];

/**
 * "Environment variable", "Credential file", "SSH key pair", "MCP OAuth" or
 * "Website login" (a built-in service; never created by users).
 */
export function serviceTypeLabel(type: string): string {
  if (type === "website_login") return "Website login";
  return SERVICE_TYPES.find((entry) => entry.value === type)?.label ?? type;
}

/** "Organization-owned" or "Global". */
function serviceOwnership(service: CredentialService): string {
  return service.organization_id ? "Organization-owned" : "Global";
}

/** Type and ownership, then the description on its own line. */
export function serviceSubtitle(service: CredentialService): string {
  const summary = `${serviceTypeLabel(service.credential_type)} · ${serviceOwnership(service)}`;
  return service.description ? `${summary}\n${service.description}` : summary;
}

export interface CredentialServiceForm {
  name: string;
  type: CredentialServiceType;
  envVarName: string;
  targetPath: string;
  oauthServerUrl: string;
  label: string;
  description: string;
}

export function emptyServiceForm(): CredentialServiceForm {
  return {
    name: "",
    type: "env",
    envVarName: "",
    targetPath: "",
    oauthServerUrl: "",
    label: "",
    description: "",
  };
}

const ENV_VAR = /^[A-Z_][A-Z0-9_]*$/;
const FOLDERS = new Set(["~", "${HOME}", "/"]);
const ROOTS = ["~/", "${HOME}/", "/"];

/** A workspace path without its leading home or root. */
function relativePath(path: string): string {
  const root = ROOTS.find((prefix) => path.startsWith(prefix));
  return root ? path.slice(root.length) : path;
}

/** Problem with a file target path (mirrors the backend), or `null`. */
function targetPathError(value: string): string | null {
  const path = value.trim();
  if (!path) return "Enter the file path in the workspace.";
  if (path.includes("\0")) return "The path must not contain null bytes.";
  if (FOLDERS.has(path) || path.endsWith("/"))
    return "The path must point to a file, not a folder.";
  if (
    relativePath(path)
      .split("/")
      .some((part) => part === "" || part === "." || part === "..")
  )
    return "The path must not contain empty, “.” or “..” segments.";
  return null;
}

/** Spaces, control characters and DEL, which the backend rejects in URLs. */
function hasControlOrSpace(text: string): boolean {
  for (let index = 0; index < text.length; index += 1) {
    const code = text.charCodeAt(index);
    if (code <= 0x20 || code === 0x7f) return true;
  }
  return false;
}

/** The authority and port of an HTTPS URL without query or fragment. */
function httpsAuthority(
  url: string,
): { authority: string; port: number | null } | null {
  const match = /^https:\/\/([^/?#]*)([^?#]*)$/i.exec(url);
  const authority = match?.[1];
  if (authority === undefined) return null;
  const host = /^(\[[0-9a-f:.]+\]|[^:[\]]+)(?::(\d{1,5}))?$/i.exec(authority);
  if (!host) return null;
  return { authority, port: host[2] === undefined ? null : Number(host[2]) };
}

/**
 * Problem with an MCP OAuth endpoint, or `null`: a fixed HTTPS URL with a
 * host and no credentials, query or fragment. Parsed by hand because React
 * Native's URL does not validate.
 */
function oauthServerUrlError(value: string): string | null {
  const url = value.trim();
  const parsed = httpsAuthority(url);
  const valid =
    parsed !== null &&
    !parsed.authority.includes("@") &&
    !hasControlOrSpace(url) &&
    (parsed.port === null || (parsed.port >= 1 && parsed.port <= 65535));
  return valid
    ? null
    : "Use an HTTPS URL without credentials, query or fragment.";
}

type ServiceFormErrors = Partial<
  Record<"name" | "envVarName" | "targetPath" | "oauthServerUrl", string>
>;

/** Problems with the target of each type; only filled-in values are checked. */
const TARGET_CHECKS: Partial<
  Record<
    CredentialServiceType,
    (form: CredentialServiceForm) => ServiceFormErrors
  >
> = {
  env: ({ envVarName }) =>
    envVarName.trim() && !ENV_VAR.test(envVarName.trim().toUpperCase())
      ? {
          envVarName:
            "Use letters, digits and underscores, starting with a letter, e.g. GITHUB_TOKEN.",
        }
      : {},
  file: ({ targetPath }) => {
    const error = targetPath.trim() ? targetPathError(targetPath) : null;
    return error ? { targetPath: error } : {};
  },
  mcp_oauth: ({ oauthServerUrl }) => {
    const error = oauthServerUrl.trim()
      ? oauthServerUrlError(oauthServerUrl)
      : null;
    return error ? { oauthServerUrl: error } : {};
  },
};

/** Validation problems keyed by field; empty required fields only block saving. */
export function validateServiceForm(
  form: CredentialServiceForm,
): ServiceFormErrors {
  return {
    ...(form.name.trim() && !slugify(form.name)
      ? { name: "Use letters or digits in the name." }
      : {}),
    ...TARGET_CHECKS[form.type]?.(form),
  };
}

/** Whether the form can be created: required fields filled and nothing invalid. */
export function isServiceFormValid(form: CredentialServiceForm): boolean {
  if (!form.name.trim() || Object.keys(validateServiceForm(form)).length)
    return false;
  switch (form.type) {
    case "env":
      return Boolean(form.envVarName.trim());
    case "file":
      return Boolean(form.targetPath.trim());
    case "mcp_oauth":
      return Boolean(form.oauthServerUrl.trim());
    default:
      return true;
  }
}

/** The create payload; the backend derives the slug from the name. */
export function serviceCreateInput(
  form: CredentialServiceForm,
): CredentialServiceCreateInput {
  return {
    name: form.name.trim(),
    slug: "",
    description: form.description.trim(),
    credential_type: form.type,
    label: form.label.trim(),
    ...(form.type === "env"
      ? { env_var_name: form.envVarName.trim().toUpperCase() }
      : {}),
    ...(form.type === "file" ? { target_path: form.targetPath.trim() } : {}),
    ...(form.type === "mcp_oauth"
      ? { oauth_server_url: form.oauthServerUrl.trim() }
      : {}),
  };
}

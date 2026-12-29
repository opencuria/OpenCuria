/**
 * Website logins in the credential pages: their fields, details and usage
 * log. Password and TOTP seed are write-only; the pages never show them.
 */
import type { WebsiteLoginForm } from "@opencuria/chat-core/websiteLogins";
import type {
  Credential,
  CredentialUsage,
} from "@opencuria/client/types/credentials";
import { errorRows } from "../../../ui/formStates";
import type {
  NativeFormRow,
  NativeFormSection,
  NativeFormTone,
} from "../../../ui/NativeForm.types";
import { formatRelative } from "../../format";

/** What agents do with a website login and who else reaches its sessions. */
export const WEBSITE_LOGIN_NOTE =
  "Agents sign in with it in the workspace browser without seeing the password. Anyone with use access to the workspace can use the signed-in sessions, and code running in the workspace could read what is typed into its browser.";

type EditLogin = (next: Partial<WebsiteLoginForm>) => void;

/**
 * Password and TOTP seed, masked. Editing, blank ones keep the stored
 * values and a switch removes the seed.
 */
function secretRows(
  form: WebsiteLoginForm,
  edit: EditLogin,
  editing: boolean,
): NativeFormRow[] {
  const password: NativeFormRow = {
    kind: "text",
    id: "password",
    label: editing ? "New password" : "Password",
    placeholder: editing ? "Leave empty to keep current password" : undefined,
    secure: true,
    value: form.password,
    onChange: (next) => {
      edit({ password: next });
    },
  };
  const totp: NativeFormRow = {
    kind: "text",
    id: "totp",
    label: editing ? "New TOTP seed" : "TOTP seed",
    placeholder: editing
      ? "Leave empty to keep current seed"
      : "Optional: base32 secret or otpauth:// link",
    secure: true,
    value: form.totpSeed,
    disabled: form.removeTotp,
    onChange: (totpSeed) => {
      edit({ totpSeed });
    },
  };
  if (!editing) return [password, totp];
  return [
    password,
    totp,
    {
      kind: "toggle",
      id: "remove-totp",
      label: "Remove TOTP",
      value: form.removeTotp,
      onChange: (removeTotp) => {
        edit({ removeTotp, totpSeed: "" });
      },
    },
  ];
}

/** The fields of a website login; stored secrets are never shown. */
export function websiteLoginRows(
  form: WebsiteLoginForm,
  edit: EditLogin,
  editing: boolean,
): NativeFormRow[] {
  return [
    {
      kind: "text",
      id: "username",
      label: "User name",
      value: form.username,
      onChange: (username) => {
        edit({ username });
      },
    },
    ...secretRows(form, edit, editing),
    {
      kind: "text",
      id: "origins",
      label: "Allowed origins",
      placeholder: "https://github.com",
      keyboard: "url",
      multiline: true,
      monospace: true,
      lines: [2, 6],
      value: form.origins,
      onChange: (origins) => {
        edit({ origins });
      },
    },
  ];
}

/** User name and allowed origins of a website login; none for other types. */
export function websiteLoginDetailRows(
  credential: Credential,
): NativeFormRow[] {
  if (credential.credential_type !== "website_login") return [];
  return [
    ...(credential.username
      ? [
          {
            kind: "value" as const,
            id: "username",
            label: "User name",
            value: credential.username,
            stacked: true,
          },
        ]
      : []),
    {
      kind: "value",
      id: "origins",
      label: "Allowed origins",
      value: credential.allowed_origins.join("\n"),
      monospace: true,
    },
  ];
}

const RESULTS: Record<
  CredentialUsage["result"],
  { label: string; tone: NativeFormTone }
> = {
  filled: { label: "Filled in", tone: "muted" },
  submitted: { label: "Filled in and submitted", tone: "muted" },
  origin_not_allowed: { label: "Blocked: site not allowed", tone: "warning" },
  no_login_form: { label: "No login form found", tone: "muted" },
};

/** One use: the site, then what happened, who, where and when. */
function usageRow(use: CredentialUsage, now: number): NativeFormRow {
  const result = RESULTS[use.result];
  return {
    kind: "item",
    id: `usage-${use.id}`,
    title: use.origin || "Unknown site",
    subtitle: [
      result.label,
      use.user_label,
      use.workspace_name,
      formatRelative(use.created_at, "", now),
    ]
      .filter(Boolean)
      .join(" · "),
    subtitleTone: result.tone,
  };
}

/** The usage log as the credential page loads it. */
interface UsageLog {
  data: CredentialUsage[] | undefined;
  error: string | null;
  loading: boolean;
  reload: () => Promise<unknown>;
}

function usageRows(usage: UsageLog, now: number): NativeFormRow[] {
  if (!usage.data)
    return usage.error
      ? errorRows(
          "usage",
          usage.error,
          () => void usage.reload(),
          usage.loading,
        )
      : [
          {
            kind: "note",
            id: "usage-loading",
            text: "Loading usage…",
            busy: true,
          },
        ];
  if (!usage.data.length)
    return [{ kind: "note", id: "usage-empty", text: "Not used yet." }];
  return usage.data.map((use) => usageRow(use, now));
}

/** The newest uses of a website login by agents, never its values. */
export function usageSection(
  usage: UsageLog,
  now = Date.now(),
): NativeFormSection {
  return { id: "usage", title: "Usage", rows: usageRows(usage, now) };
}

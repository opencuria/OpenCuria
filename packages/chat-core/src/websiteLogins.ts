/**
 * Website-login forms of the web and native clients. The server validates
 * and normalizes; password and TOTP seed are write-only.
 */

import type { components } from "./generated/openapi";

type WebsiteLoginIn = components["schemas"]["WebsiteLoginIn"];

/** What a website-login form holds. */
export interface WebsiteLoginForm {
  username: string;
  password: string;
  totpSeed: string;
  /** One origin per line (commas separate too). */
  origins: string;
  /** Editing only: drop the stored TOTP seed. */
  removeTotp: boolean;
}

export function emptyWebsiteLoginForm(
  username = "",
  origins: readonly string[] = [],
): WebsiteLoginForm {
  return {
    username,
    password: "",
    totpSeed: "",
    origins: origins.join("\n"),
    removeTotp: false,
  };
}

/** The origins a user typed, trimmed and without blanks or repeats. */
export function parseOrigins(text: string): string[] {
  return [
    ...new Set(
      text
        .split(/[\n,]/)
        .map((origin) => origin.trim())
        .filter(Boolean),
    ),
  ];
}

/** Whether a new login has what the server requires. */
export function websiteLoginComplete(form: WebsiteLoginForm): boolean {
  return Boolean(form.password) && parseOrigins(form.origins).length > 0;
}

/**
 * The payload of a form: a new login sends everything; an edit leaves out a
 * blank password or seed (kept) and sends an empty seed to remove it.
 */
export function websiteLoginInput(
  form: WebsiteLoginForm,
  editing: boolean,
): WebsiteLoginIn {
  const totp = form.removeTotp ? "" : form.totpSeed.trim();
  return {
    username: form.username.trim(),
    allowed_origins: parseOrigins(form.origins),
    ...(form.password || !editing ? { password: form.password } : {}),
    ...(totp || form.removeTotp || !editing
      ? { totp_seed: totp || (editing ? "" : null) }
      : {}),
  };
}

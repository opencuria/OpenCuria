/** Pure naming and mention helpers shared by chat upload clients. */

/** Workspace directory chat uploads are stored in (created on upload). */
export const CHAT_UPLOAD_DIR = "/workspace/.opencuria/user-uploaded";

/** Sanitize browser filename input to the runner-compatible safe name. */
export function sanitizeUploadFilename(name: string): string {
  const raw = (name ?? "").trim();
  const safe = raw.replace(/[^a-zA-Z0-9._-]/g, "_");
  if (!safe || safe === "." || safe === "..") return "upload";
  return safe;
}

/** Single `@file:` mention token (without trailing space). */
function buildUploadMentionToken(path: string): string {
  return `@file:${path}`;
}

/** Append unseen `@file:` references, separated from existing text by newline. */
export function appendUploadMentions(prompt: string, paths: string[]): string {
  const fresh = paths.filter((path) => !hasUploadMention(prompt, path));
  if (fresh.length === 0) return prompt;
  const block = `${fresh.map((path) => buildUploadMentionToken(path)).join(" ")} `;
  return prompt ? `${prompt}\n${block}` : block;
}

/**
 * True when `prompt` already references `path` via an exact `@file:` token.
 * @internal Exported for its tests.
 */
export function hasUploadMention(prompt: string, path: string): boolean {
  const escaped = path.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?:^|\\s)@file:${escaped}(?=\\s|$)`).test(prompt);
}

import { classifyWorkspaceFile } from "./workspaceFileRefs";
import { HARNESS_AGENT_NAMES } from "./harnessMentions";

interface ComposerTextSegment {
  kind: "text";
  text: string;
  start: number;
  end: number;
}
export interface ComposerFileToken {
  kind: "file";
  raw: string;
  path: string;
  name: string;
  start: number;
  end: number;
}
interface ComposerAgentToken {
  kind: "agent";
  raw: string;
  name: string;
  start: number;
  end: number;
}
export type ComposerToken = ComposerFileToken | ComposerAgentToken;
export type ComposerSegment = ComposerTextSegment | ComposerToken;

/** Only complete workspace references become chips. Keep arbitrary user text untouched. */
export function parseComposerSegments(text: string): ComposerSegment[] {
  if (!text) return [];
  const result: ComposerSegment[] = [];
  const pattern = /@(?:file:(\/workspace\/[^\s<>"`\\]+)|agent:([\w-]+))/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    const token = mentionToken(text, match);
    if (!token) continue;
    if (token.start > last) result.push(textSegment(text, last, token.start));
    result.push(token);
    last = token.end;
  }
  if (last < text.length) result.push(textSegment(text, last, text.length));
  return result;
}

function textSegment(
  text: string,
  start: number,
  end: number,
): ComposerTextSegment {
  return { kind: "text", text: text.slice(start, end), start, end };
}

/**
 * The chip of a mention that stands on its own (whitespace before it,
 * whitespace or sentence punctuation after it), or null.
 */
function mentionToken(
  text: string,
  match: RegExpExecArray,
): ComposerToken | null {
  const start = match.index;
  if (start > 0 && !/\s/.test(text.charAt(start - 1))) return null;
  const [whole, filePath, agentName] = match;
  // Sentence punctuation is not part of a mention, but a dot in a filename is.
  const raw = filePath ? whole.replace(/[),;!?\]]+$/, "") : whole;
  const end = start + raw.length;
  if (end < text.length && !/[\s),;!?\]]/.test(text.charAt(end))) return null;
  if (filePath) return fileToken(raw, start, end);
  if (!agentName || !HARNESS_AGENT_NAMES.some((agent) => agent === agentName))
    return null;
  return { kind: "agent", name: agentName, raw, start, end };
}

/** A file chip; paths with `.`/`..` parts or without a file name are none. */
function fileToken(
  raw: string,
  start: number,
  end: number,
): ComposerFileToken | null {
  const path = raw.slice("@file:".length);
  const parts = path.split("/");
  const name = parts[parts.length - 1];
  if (!name || parts.some((part) => part === ".." || part === ".")) return null;
  return { kind: "file", path, name, raw, start, end };
}

export function imageMentionTokens(text: string): ComposerFileToken[] {
  return parseComposerSegments(text).filter(
    (part): part is ComposerFileToken =>
      part.kind === "file" && classifyWorkspaceFile(part.path) === "image",
  );
}

/** Remove exactly one token, not a similarly named mention elsewhere. */
export function removeComposerToken(
  text: string,
  start: number,
  end: number,
): { text: string; cursor: number } {
  const token = parseComposerSegments(text).find(
    (part) => part.kind !== "text" && part.start === start && part.end === end,
  );
  if (!token) return { text, cursor: Math.min(start, text.length) };
  // Consume one following separator, or the separator preceding an end-of-line token.
  let from = start;
  let to = end;
  if (text[to] === " ") to++;
  else if (from > 0 && text[from - 1] === " ") from--;
  return { text: text.slice(0, from) + text.slice(to), cursor: from };
}

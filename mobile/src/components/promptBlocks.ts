import { marked } from "marked";
import {
  parseComposerSegments,
  type ComposerFileToken,
  type ComposerToken,
} from "@opencuria/chat-core/composerTokens";
import { classifyWorkspaceFile } from "@opencuria/chat-core/workspaceFileRefs";

/** Inline styles a prompt run inherits from its Markdown. */
interface PromptRunStyle {
  strong?: boolean;
  em?: boolean;
  strike?: boolean;
  code?: boolean;
  /** Link target; the run is pressable. */
  href?: string | undefined;
}

/** A run of a prompt paragraph: styled text, or a mention drawn as a chip. */
export type PromptRun =
  | ({ kind: "text"; text: string } & PromptRunStyle)
  | { kind: "mention"; token: ComposerToken };

/**
 * A prompt block. Paragraphs with mentions are laid out natively so their
 * chips flow with the text, as in the webapp; everything else stays native
 * Markdown, where file mentions become links.
 */
type PromptBlock =
  | { kind: "paragraph"; runs: PromptRun[] }
  | { kind: "markdown"; markdown: string };

export interface PromptLayout {
  blocks: PromptBlock[];
  /** Image mentions outside code, shown as thumbnails below the bubble. */
  images: ComposerFileToken[];
}

interface LexToken {
  type?: string;
  raw?: string;
  text?: string;
  href?: string;
  tokens?: LexToken[];
}

/** Unterminated or fenced code keeps its mentions as typed. */
const INLINE_CODE = /(`+)[\s\S]*?\1/g;

/** marked's tokens, or `null` when it cannot lex the prompt. */
function lexPrompt(markdown: string): LexToken[] | null {
  try {
    return marked.lexer(markdown);
  } catch {
    return null;
  }
}

/** The runs of a paragraph that mentions something, else `null`. */
function mentionParagraph(token: LexToken): PromptRun[] | null {
  if (token.type !== "paragraph" || hasImage(token.tokens ?? [])) return null;
  const runs = inlineRuns(token.tokens ?? [], {});
  return runs.some((run) => run.kind === "mention") ? runs : null;
}

/** A token's source for native Markdown; prose gets its file links. */
function markdownSource(token: LexToken, images: ComposerFileToken[]): string {
  return token.type === "code" || token.type === "html"
    ? (token.raw ?? "")
    : linkMentions(token.raw ?? "", images);
}

/** Lay out a sent prompt: mention chips in paragraphs, Markdown elsewhere. */
export function promptLayout(markdown: string): PromptLayout {
  const tokens = markdown.includes("@") ? lexPrompt(markdown) : null;
  if (!tokens) return { blocks: plain(markdown), images: [] };
  const blocks: PromptBlock[] = [];
  const images: ComposerFileToken[] = [];
  let pending = "";
  const flush = () => {
    if (pending.trim()) blocks.push({ kind: "markdown", markdown: pending });
    pending = "";
  };
  for (const token of tokens) {
    const runs = mentionParagraph(token);
    if (!runs) {
      pending += markdownSource(token, images);
      continue;
    }
    flush();
    blocks.push({ kind: "paragraph", runs });
    for (const run of runs)
      if (run.kind === "mention") addImage(images, run.token);
  }
  flush();
  return { blocks, images };
}

function plain(markdown: string): PromptBlock[] {
  return markdown.trim() ? [{ kind: "markdown", markdown }] : [];
}

function hasImage(tokens: LexToken[]): boolean {
  return tokens.some(
    (token) => token.type === "image" || hasImage(token.tokens ?? []),
  );
}

function addImage(images: ComposerFileToken[], token: ComposerToken): void {
  if (
    token.kind === "file" &&
    classifyWorkspaceFile(token.path) === "image" &&
    !images.some((image) => image.path === token.path)
  )
    images.push(token);
}

/** Plain text with its mentions; a soft break reads as a space. */
function textRuns(text: string, style: PromptRunStyle): PromptRun[] {
  return parseComposerSegments(text.replace(/\n/g, " ")).map((segment) =>
    segment.kind === "text"
      ? { kind: "text", text: segment.text, ...style }
      : { kind: "mention", token: segment },
  );
}

type TokenRuns = (token: LexToken, style: PromptRunStyle) => PromptRun[];

/** A wrapper token styles the runs inside it. */
function wrapped(
  restyle: (style: PromptRunStyle, token: LexToken) => PromptRunStyle,
): TokenRuns {
  return (token, style) =>
    inlineRuns(token.tokens ?? [], restyle(style, token));
}

const textToken: TokenRuns = (token, style) =>
  token.tokens?.length
    ? inlineRuns(token.tokens, style)
    : textRuns(token.text ?? "", style);

/** The runs of each inline token type; others show their source. */
const TOKEN_RUNS = new Map<string, TokenRuns>([
  ["text", textToken],
  ["escape", textToken],
  ["strong", wrapped((style) => ({ ...style, strong: true }))],
  ["em", wrapped((style) => ({ ...style, em: true }))],
  ["del", wrapped((style) => ({ ...style, strike: true }))],
  ["link", wrapped((style, token) => ({ ...style, href: token.href }))],
  [
    "codespan",
    (token, style) => [
      { kind: "text", text: token.text ?? "", ...style, code: true },
    ],
  ],
  ["br", (_token, style) => [{ kind: "text", text: "\n", ...style }]],
]);

function tokenRuns(token: LexToken, style: PromptRunStyle): PromptRun[] {
  const runs = TOKEN_RUNS.get(token.type ?? "");
  return runs
    ? runs(token, style)
    : [{ kind: "text", text: token.raw ?? "", ...style }];
}

function inlineRuns(tokens: LexToken[], style: PromptRunStyle): PromptRun[] {
  return tokens.flatMap((token) => tokenRuns(token, style));
}

/** File mentions in native Markdown become links that open the file. */
function linkMentions(raw: string, images: ComposerFileToken[]): string {
  if (!raw.includes("@file:")) return raw;
  let result = "";
  let last = 0;
  for (const code of raw.matchAll(INLINE_CODE)) {
    result += linkProse(raw.slice(last, code.index), images) + code[0];
    last = code.index + code[0].length;
  }
  return result + linkProse(raw.slice(last), images);
}

function linkProse(text: string, images: ComposerFileToken[]): string {
  return parseComposerSegments(text)
    .map((segment) => {
      if (segment.kind !== "file")
        return segment.kind === "text" ? segment.text : segment.raw;
      addImage(images, segment);
      return `[${segment.name.replace(/[[\]\\]/g, "")}](<${segment.path}>)`;
    })
    .join("");
}

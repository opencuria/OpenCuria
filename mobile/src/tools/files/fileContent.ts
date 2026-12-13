import { classifyWorkspaceFile } from "@opencuria/chat-core/workspaceFileRefs";
import { TEXT_PREVIEW_MAX_BYTES } from "@opencuria/chat-core/workspaceFiles";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { createUtf8StreamDecoder } from "../utf8";

/** U+FEFF: a byte order mark some editors write at the start of UTF-8 files. */
const BYTE_ORDER_MARK = "\uFEFF";
export interface WorkspaceText {
  text: string;
  truncated: boolean;
  size: number;
}

export class BinaryFileError extends Error {
  constructor() {
    super("This file is not text.");
    this.name = "BinaryFileError";
  }
}

/** True when the leading bytes look binary (NUL byte, as git decides). */
function looksBinary(bytes: Uint8Array): boolean {
  const end = Math.min(bytes.length, 8000);
  for (let index = 0; index < end; index += 1)
    if (bytes[index] === 0) return true;
  return false;
}

/** Read the beginning of a workspace file as UTF-8 text (like t3code). */
export async function readWorkspaceText(
  client: { files: Pick<OpenCuriaClient["files"], "readBytes"> },
  workspaceId: string,
  path: string,
): Promise<WorkspaceText> {
  const { link, bytes, truncated } = await client.files.readBytes(
    workspaceId,
    path,
    { maxBytes: TEXT_PREVIEW_MAX_BYTES },
  );
  if (looksBinary(bytes)) throw new BinaryFileError();
  const text = createUtf8StreamDecoder().decode(bytes);
  return {
    text: text.startsWith(BYTE_ORDER_MARK) ? text.slice(1) : text,
    truncated,
    size: link.size,
  };
}

/** Parser state of the table preview. */
class DelimitedParser {
  readonly rows: string[][] = [];
  private row: string[] = [];
  private cell = "";
  private quoted = false;

  constructor(
    private readonly text: string,
    private readonly delimiter: string,
  ) {}

  /** Consumes the character at `index`; returns the next index. */
  step(index: number): number {
    const char = this.text.charAt(index);
    if (this.quoted) return this.quotedStep(char, index);
    if (char === '"' && this.cell === "") this.quoted = true;
    else if (char === this.delimiter) this.endCell();
    else if (char === "\n" || char === "\r") return this.endRow(char, index);
    else this.cell += char;
    return index + 1;
  }

  /** The last row, if the text does not end with a line break. */
  finish(): string[][] {
    if (this.cell !== "" || this.row.length) {
      this.endCell();
      this.rows.push(this.row);
    }
    return this.rows;
  }

  private quotedStep(char: string, index: number): number {
    if (char !== '"') {
      this.cell += char;
      return index + 1;
    }
    if (this.text.charAt(index + 1) === '"') {
      this.cell += '"';
      return index + 2;
    }
    this.quoted = false;
    return index + 1;
  }

  private endCell(): void {
    this.row.push(this.cell);
    this.cell = "";
  }

  private endRow(char: string, index: number): number {
    const crlf = char === "\r" && this.text.charAt(index + 1) === "\n";
    this.endCell();
    this.rows.push(this.row);
    this.row = [];
    return index + (crlf ? 2 : 1);
  }
}

/** Minimal RFC 4180 parser for the table preview (quotes, escaped quotes, CRLF). */
export function parseDelimited(
  text: string,
  delimiter: string,
  maxRows = 2000,
): string[][] {
  const parser = new DelimitedParser(text, delimiter);
  for (let index = 0; index < text.length; ) {
    index = parser.step(index);
    if (parser.rows.length >= maxRows) return parser.rows;
  }
  return parser.finish();
}

export function delimiterFor(path: string): string | null {
  const lower = path.toLowerCase();
  if (lower.endsWith(".csv")) return ",";
  if (lower.endsWith(".tsv")) return "\t";
  return null;
}

export function isMarkdownPath(path: string): boolean {
  return /\.(md|markdown|mdx|mkd)$/i.test(path);
}

export function isImagePath(path: string): boolean {
  return /\.(png|jpe?g|gif|webp|bmp|heic|heif|avif|ico)$/i.test(path);
}

export function isPdfPath(path: string): boolean {
  return /\.pdf$/i.test(path);
}

export function isSvgPath(path: string): boolean {
  return /\.svg$/i.test(path);
}

/** Prefer TypeScript source over the ambiguous MPEG transport-stream suffix. */
export function isVideoPath(path: string): boolean {
  return !/\.ts$/i.test(path) && classifyWorkspaceFile(path) === "video";
}

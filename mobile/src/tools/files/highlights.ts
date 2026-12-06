// Adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-highlights/LICENSE.
import { requireOptionalNativeModule } from "expo";

import { highlightLanguageId } from "./highlightLanguage";
import { HIGHLIGHTS_THEME_STYLES } from "./highlights.generated";

type HighlightScheme = "light" | "dark";

export interface HighlightedToken {
  readonly content: string;
  readonly color: string | null;
  readonly fontStyle: number | null;
}

const LINE_END = 0xffffffff;
// Longer lines stay one plain token so a minified line does not become
// thousands of native text runs.
const MAX_HIGHLIGHTED_LINE_LENGTH = 1_000;

// @pierre/highlights compiled to native code (mobile/modules/opencuria-highlights). Missing
// from binaries built before it shipped, where code renders as plain text.
const nativeHighlights = requireOptionalNativeModule<{
  tokenize(source: string, language: number): ArrayBuffer | null;
}>("OpenCuriaHighlights");

export interface TokenizedCode {
  /** Retained UTF-16 source, compact native records, and line indexes. */
  readonly byteLength: number;
  readonly lineCount: number;
  readonly highlightLine: (
    index: number,
    scheme: HighlightScheme,
  ) => readonly HighlightedToken[] | undefined;
}

const PLAIN_STYLE: readonly [string | null, number | null] = [null, null];

/** Index of each line's first record (native) or character (plain). */
function lineStartsOf(code: string, records: Uint32Array | null): Uint32Array {
  const offsets = [0];
  if (records) {
    for (let record = 0; record < records.length; record += 2) {
      if (records[record + 1] === LINE_END) offsets.push(record + 2);
    }
  } else {
    for (
      let at = code.indexOf("\n");
      at !== -1;
      at = code.indexOf("\n", at + 1)
    )
      offsets.push(at + 1);
  }
  return Uint32Array.from(offsets);
}

/** A line without native records: one plain token, without its line break. */
function plainLine(
  code: string,
  first: number,
  next: number | undefined,
): HighlightedToken[] {
  const end =
    next === undefined ? code.length : next - (code[next - 2] === "\r" ? 2 : 1);
  const content = code.slice(first, end);
  return content ? [{ content, color: null, fontStyle: null }] : [];
}

interface NativeLine {
  code: string;
  records: Uint32Array;
  /** First and past-the-last record of the line. */
  first: number;
  last: number;
}

/** The color and font style of a style index; the first style otherwise. */
function styleOf(
  styles: readonly (readonly [string, number])[],
  index: number | undefined,
): readonly [string | null, number | null] {
  return styles[index ?? 0] ?? styles[0] ?? PLAIN_STYLE;
}

/** The tokens of a line from its native records (end offset, style index). */
function nativeLine(
  { code, records, first, last }: NativeLine,
  scheme: HighlightScheme,
): HighlightedToken[] {
  let start = first === 0 ? 0 : (records[first - 2] ?? 0);
  const end = last === first ? start : (records[last - 2] ?? start);
  if (end - start > MAX_HIGHLIGHTED_LINE_LENGTH) {
    return [{ content: code.slice(start, end), color: null, fontStyle: null }];
  }
  const styles = HIGHLIGHTS_THEME_STYLES[scheme];
  const line: HighlightedToken[] = [];
  for (let at = first; at < last; at += 2) {
    const tokenEnd = records[at] ?? start;
    if (tokenEnd <= start) continue;
    const [color, fontStyle] = styleOf(styles, records[at + 1]);
    line.push({ content: code.slice(start, tokenEnd), color, fontStyle });
    start = tokenEnd;
  }
  return line;
}

/** Keep native records compact; expand only lines a client will display. */
export function tokenizeCode(code: string, language: string): TokenizedCode {
  const id = highlightLanguageId(language);
  const buffer =
    id === 0 ? null : (nativeHighlights?.tokenize(code, id) ?? null);
  const records = buffer ? new Uint32Array(buffer) : null;
  const lineStarts = lineStartsOf(code, records);
  return {
    byteLength:
      code.length * 2 + (records?.byteLength ?? 0) + lineStarts.byteLength,
    lineCount: lineStarts.length,
    highlightLine(index, scheme) {
      const first = lineStarts[index];
      if (index < 0 || first === undefined) return undefined;
      const next = lineStarts[index + 1];
      if (!records) return plainLine(code, first, next);
      const last = next === undefined ? records.length : next - 2;
      return nativeLine({ code, records, first, last }, scheme);
    },
  };
}

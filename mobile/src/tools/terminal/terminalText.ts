const ESC = 0x1b;
const BEL = 0x07;

const inRange = (code: number, low: number, high: number) =>
  code >= low && code <= high;

/** End of a CSI sequence `ESC [ params intermediates final` at `start`, or -1. */
function csiEnd(text: string, start: number): number {
  if (text.charAt(start + 1) !== "[") return -1;
  let index = start + 2;
  while (inRange(text.charCodeAt(index), 0x30, 0x3f)) index += 1;
  while (inRange(text.charCodeAt(index), 0x20, 0x2f)) index += 1;
  return inRange(text.charCodeAt(index), 0x40, 0x7e) ? index + 1 : -1;
}

/** End of an OSC sequence `ESC ] … (BEL | ESC \)` at `start`, or -1. */
function oscEnd(text: string, start: number): number {
  if (text.charAt(start + 1) !== "]") return -1;
  let index = start + 2;
  while (index < text.length) {
    const code = text.charCodeAt(index);
    if (code === BEL) return index + 1;
    if (code === ESC) return text.charAt(index + 1) === "\\" ? index + 2 : -1;
    index += 1;
  }
  return -1;
}

/** End of a two-character escape (`ESC D`, `ESC M`, …) at `start`, or -1. */
function shortEscapeEnd(text: string, start: number): number {
  const code = text.charCodeAt(start + 1);
  return inRange(code, 0x40, 0x5a) || inRange(code, 0x5c, 0x5f)
    ? start + 2
    : -1;
}

/** Where the escape sequence at `start` ends, or -1 if none starts there. */
function escapeEnd(text: string, start: number): number {
  for (const end of [csiEnd, oscEnd, shortEscapeEnd]) {
    const found = end(text, start);
    if (found >= 0) return found;
  }
  return -1;
}

/**
 * Terminal output without ANSI escape sequences (colors, cursor moves, window
 * titles) and without carriage returns that only rewind a line.
 */
export function plainTerminalText(output: string): string {
  let plain = "";
  let index = 0;
  while (index < output.length) {
    const end =
      output.charCodeAt(index) === ESC ? escapeEnd(output, index) : -1;
    if (end >= 0) {
      index = end;
      continue;
    }
    plain += output.charAt(index);
    index += 1;
  }
  return plain.replace(/\r(?!\n)/g, "");
}

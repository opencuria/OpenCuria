// Adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-terminal/LICENSE.

export type PendingModifier = "ctrl" | "meta";
export type HostPlatform = "mac" | "linux" | "windows" | "unknown";

/**
 * Largest single terminal write; `chunkTerminalWrite` splits longer input.
 * @internal Exported for its tests.
 */
export const TERMINAL_WRITE_MAX_LENGTH = 65_536;

export type ModifiedTerminalInput =
  | { readonly kind: "write"; readonly data: string }
  | { readonly kind: "paste" };

/** C0 controls other than tab, LF and CR, and DEL: unsafe in a paste. */
function isUnsafePasteCode(code: number): boolean {
  if (code === 0x7f) return true;
  return code <= 0x1f && code !== 0x09 && code !== 0x0a && code !== 0x0d;
}

/** Ctrl with a symbol key: the control character it types. */
const CTRL_SYMBOLS = new Map([
  ["@", "\u0000"],
  ["[", "\u001b"],
  ["\\", "\u001c"],
  ["]", "\u001d"],
  ["^", "\u001e"],
  ["_", "\u001f"],
  ["?", "\u007f"],
]);

function applyCtrlModifier(input: string): string {
  const firstCharacter = input.charAt(0);
  if (!firstCharacter) {
    return input;
  }

  const lowerCharacter = firstCharacter.toLowerCase();
  if (lowerCharacter >= "a" && lowerCharacter <= "z") {
    return String.fromCharCode(lowerCharacter.charCodeAt(0) - 96);
  }

  return CTRL_SYMBOLS.get(firstCharacter) ?? input;
}

/** Use the device clipboard for host paste chords; forwarding Ctrl+V to PowerShell pastes the host clipboard. */
export function resolveModifiedTerminalInput(input: {
  readonly data: string;
  readonly modifier: PendingModifier;
  readonly hostPlatform: HostPlatform;
}): ModifiedTerminalInput {
  const pasteModifier: PendingModifier =
    input.hostPlatform === "mac" ? "meta" : "ctrl";
  if (input.modifier === pasteModifier && input.data.toLowerCase() === "v") {
    return { kind: "paste" };
  }

  if (
    input.data.length === 3 &&
    input.data.startsWith("\u001b[") &&
    /[ABCD]/.test(input.data.charAt(2))
  ) {
    return {
      kind: "write",
      data: `\u001b[1;${input.modifier === "ctrl" ? "5" : "3"}${input.data.charAt(2)}`,
    };
  }

  return {
    kind: "write",
    data:
      input.modifier === "ctrl"
        ? applyCtrlModifier(input.data)
        : `\u001b${input.data}`,
  };
}

/** No DECSET 2004 state, so omit bracket markers. Strip unsafe controls and use CR; raw-mode TUIs read LF as Ctrl+J. */
export function encodeTerminalPaste(text: string): string {
  let safe = "";
  for (const character of text)
    safe += isUnsafePasteCode(character.charCodeAt(0)) ? " " : character;
  return safe.replace(/\r\n|\n/g, "\r");
}

export function chunkTerminalWrite(data: string): readonly string[] {
  const chunks: string[] = [];
  let start = 0;
  while (start < data.length) {
    let end = Math.min(start + TERMINAL_WRITE_MAX_LENGTH, data.length);
    const last = data.charCodeAt(end - 1);
    if (end < data.length && last >= 0xd800 && last <= 0xdbff) {
      end -= 1;
    }
    chunks.push(data.slice(start, end));
    start = end;
  }
  return chunks;
}

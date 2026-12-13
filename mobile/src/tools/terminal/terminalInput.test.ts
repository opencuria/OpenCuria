// Adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-terminal/LICENSE.

import { describe, expect, it } from "vitest";

import {
  chunkTerminalWrite,
  encodeTerminalPaste,
  resolveModifiedTerminalInput,
} from "./terminalInput";

/** Largest single terminal write (terminalInput.ts). */
const TERMINAL_WRITE_MAX_LENGTH = 65_536;

const byte = (code: number) => String.fromCharCode(code);
const ESC = byte(0x1b);
const CTRL_V = byte(0x16);

describe("resolveModifiedTerminalInput", () => {
  it.each(["A", "B", "C", "D"])(
    "encodes ctrl+arrow %s with the cursor modifier",
    (arrow) => {
      expect(
        resolveModifiedTerminalInput({
          data: `${ESC}[${arrow}`,
          modifier: "ctrl",
          hostPlatform: "linux",
        }),
      ).toEqual({ kind: "write", data: `${ESC}[1;5${arrow}` });
    },
  );

  it.each(["A", "B", "C", "D"])(
    "encodes meta+arrow %s with the cursor modifier",
    (arrow) => {
      expect(
        resolveModifiedTerminalInput({
          data: `${ESC}[${arrow}`,
          modifier: "meta",
          hostPlatform: "linux",
        }),
      ).toEqual({ kind: "write", data: `${ESC}[1;3${arrow}` });
    },
  );

  it.each(["a", "", ESC, `${ESC}[H`, `${ESC}[1;5D`, `${ESC}[D\n`])(
    "preserves non-arrow modifier handling for %j",
    (data) => {
      expect(
        resolveModifiedTerminalInput({
          data,
          modifier: "meta",
          hostPlatform: "linux",
        }),
      ).toEqual({
        kind: "write",
        data: `${ESC}${data}`,
      });
    },
  );

  it("pastes on ctrl+v for windows, linux, and unknown hosts", () => {
    for (const hostPlatform of ["windows", "linux", "unknown"] as const) {
      expect(
        resolveModifiedTerminalInput({
          data: "v",
          modifier: "ctrl",
          hostPlatform,
        }),
      ).toEqual({
        kind: "paste",
      });
      expect(
        resolveModifiedTerminalInput({
          data: "V",
          modifier: "ctrl",
          hostPlatform,
        }),
      ).toEqual({
        kind: "paste",
      });
    }
  });

  it("pastes on cmd+v and forwards raw ctrl+v on mac hosts", () => {
    expect(
      resolveModifiedTerminalInput({
        data: "v",
        modifier: "meta",
        hostPlatform: "mac",
      }),
    ).toEqual({ kind: "paste" });
    expect(
      resolveModifiedTerminalInput({
        data: "v",
        modifier: "ctrl",
        hostPlatform: "mac",
      }),
    ).toEqual({ kind: "write", data: CTRL_V });
  });
});

describe("ctrl with a symbol key", () => {
  it.each([
    ["@", 0x00],
    ["[", 0x1b],
    ["\\", 0x1c],
    ["]", 0x1d],
    ["^", 0x1e],
    ["_", 0x1f],
    ["?", 0x7f],
  ])("types the control character of ctrl+%s", (key, code) => {
    expect(
      resolveModifiedTerminalInput({
        data: key,
        modifier: "ctrl",
        hostPlatform: "linux",
      }),
    ).toEqual({ kind: "write", data: byte(code) });
  });

  it("passes other keys through unchanged", () => {
    expect(
      resolveModifiedTerminalInput({
        data: "1",
        modifier: "ctrl",
        hostPlatform: "linux",
      }),
    ).toEqual({ kind: "write", data: "1" });
  });
});

describe("encodeTerminalPaste", () => {
  it("turns LF and CRLF line breaks into a single carriage return each", () => {
    expect(encodeTerminalPaste("one\ntwo\r\nthree\n")).toBe(
      "one\rtwo\rthree\r",
    );
  });

  it("replaces unsafe control bytes with spaces but keeps tabs", () => {
    expect(encodeTerminalPaste(`a${byte(0)}b${ESC}c${byte(0x7f)}d\te`)).toBe(
      "a b c d\te",
    );
  });

  it("replaces every C0 control but tab, LF and CR, and DEL", () => {
    const codes = Array.from({ length: 0x80 }, (_, code) => code);
    const unsafe = (code: number) =>
      code === 0x7f || (code < 0x20 && ![0x09, 0x0a, 0x0d].includes(code));
    expect(encodeTerminalPaste(codes.map(byte).join(""))).toBe(
      codes
        .map((code) => (unsafe(code) ? " " : byte(code)))
        .join("")
        .replace("\n", "\r"),
    );
  });

  it("never lets a bracketed-paste end marker reach the shell", () => {
    expect(encodeTerminalPaste(`safe${ESC}[201~; rm -rf /\n`)).toBe(
      "safe [201~; rm -rf /\r",
    );
  });
});

describe("chunkTerminalWrite", () => {
  it("splits oversized writes so every chunk fits the contract", () => {
    const chunks = chunkTerminalWrite(
      "y".repeat(TERMINAL_WRITE_MAX_LENGTH * 2 + 5),
    );
    expect(chunks.map((chunk) => chunk.length)).toEqual([
      TERMINAL_WRITE_MAX_LENGTH,
      TERMINAL_WRITE_MAX_LENGTH,
      5,
    ]);
    expect(chunks.join("")).toHaveLength(TERMINAL_WRITE_MAX_LENGTH * 2 + 5);
  });

  it("does not cut a surrogate pair in half at the boundary", () => {
    const data = `${"z".repeat(TERMINAL_WRITE_MAX_LENGTH - 1)}😀tail`;
    const chunks = chunkTerminalWrite(data);
    expect(chunks[0]).toHaveLength(TERMINAL_WRITE_MAX_LENGTH - 1);
    expect(chunks[1]).toBe("😀tail");
    expect(chunks.join("")).toBe(data);
  });
});

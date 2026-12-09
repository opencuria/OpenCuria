import { describe, expect, it } from "vitest";
import {
  base64ToBytes,
  createUtf8StreamDecoder,
  encodeTerminalInput,
} from "./utf8";

const nodeUtf8 = (text: string) => Uint8Array.from(Buffer.from(text, "utf8"));
const nodeBase64 = (text: string) =>
  Buffer.from(text, "utf8").toString("base64");

describe("terminal UTF-8 codec", () => {
  it("encodes input like Node's base64 UTF-8", () => {
    const lone = ["\ud800x", "x\udc00", "\ud83d"];
    for (const text of [
      "ls -la\r",
      "äöü €",
      "🚀 done",
      "\u001b[A",
      "",
      ...lone,
    ])
      expect(encodeTerminalInput(text)).toBe(nodeBase64(text));
  });

  it("round-trips bytes through base64", () => {
    for (const text of ["Grüße 🌍", "a", "ab", "abc"])
      expect(Array.from(base64ToBytes(encodeTerminalInput(text)))).toEqual(
        Array.from(nodeUtf8(text)),
      );
  });

  it("keeps multi-byte characters split across output chunks", () => {
    const decoder = createUtf8StreamDecoder();
    const bytes = nodeUtf8("a€🚀b");
    const parts = [
      bytes.subarray(0, 2),
      bytes.subarray(2, 5),
      bytes.subarray(5),
    ];
    expect(parts.map((part) => decoder.decode(part)).join("")).toBe("a€🚀b");
  });

  it("replaces invalid bytes instead of stalling", () => {
    const decoder = createUtf8StreamDecoder();
    expect(decoder.decode(Uint8Array.from([0x61, 0xff, 0x62]))).toBe("a�b");
  });
});

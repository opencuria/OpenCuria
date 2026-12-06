import { describe, expect, it } from "vitest";
import { plainTerminalText } from "./terminalText";

const ESC = "\u001b";
const BEL = "\u0007";

describe("plainTerminalText", () => {
  it("drops colors, cursor moves and private modes", () => {
    expect(
      plainTerminalText(
        `${ESC}[1;32mok${ESC}[0m ${ESC}[2K${ESC}[?25l${ESC}[3 qdone`,
      ),
    ).toBe("ok done");
  });

  it("drops window titles ended by BEL or ST", () => {
    expect(
      plainTerminalText(`${ESC}]0;title${BEL}a${ESC}]2;other${ESC}\\b`),
    ).toBe("ab");
  });

  it("drops two-character escapes but keeps an unfinished CSI", () => {
    expect(plainTerminalText(`${ESC}Mx${ESC}Dy${ESC}[12`)).toBe(`xy${ESC}[12`);
  });

  it("drops only the start of an unterminated title", () => {
    expect(plainTerminalText(`${ESC}]0;title`)).toBe("0;title");
  });

  it("keeps line breaks but drops carriage returns that rewind a line", () => {
    expect(plainTerminalText("one\r\ntwo\rthree")).toBe("one\r\ntwothree");
  });
});

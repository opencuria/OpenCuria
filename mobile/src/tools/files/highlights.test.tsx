import { highlightLanguageId } from "./highlightLanguage";
import { tokenizeCode } from "./highlights";
import { HIGHLIGHTS_THEME_STYLES } from "./highlights.generated";

const LINE_END = 0xffffffff;
let mockTokenize:
  | ((source: string, language: number) => ArrayBuffer | null)
  | null = null;

jest.mock("expo", () => ({
  requireOptionalNativeModule: () => ({
    tokenize: (source: string, language: number) =>
      mockTokenize?.(source, language) ?? null,
  }),
}));

/** Native records: (end offset, style index) pairs; a line ends with LINE_END. */
function records(...pairs: number[]): ArrayBuffer {
  return Uint32Array.from(pairs).buffer;
}

beforeEach(() => {
  mockTokenize = null;
});

describe("tokenizeCode", () => {
  it("shows lines as plain tokens without native records", () => {
    const code = tokenizeCode("one\r\ntwo\n\nlast", "text");
    expect(code.lineCount).toBe(4);
    expect(code.highlightLine(0, "light")).toEqual([
      { content: "one", color: null, fontStyle: null },
    ]);
    expect(code.highlightLine(1, "dark")).toEqual([
      { content: "two", color: null, fontStyle: null },
    ]);
    expect(code.highlightLine(2, "light")).toEqual([]);
    expect(code.highlightLine(3, "light")).toEqual([
      { content: "last", color: null, fontStyle: null },
    ]);
    expect(code.highlightLine(4, "light")).toBeUndefined();
    expect(code.highlightLine(-1, "light")).toBeUndefined();
  });

  it("asks the native highlighter only for known languages", () => {
    const tokenize = jest.fn(() => null);
    mockTokenize = tokenize;
    tokenizeCode("x", "text");
    expect(tokenize).not.toHaveBeenCalled();
    tokenizeCode("x", "typescript");
    expect(tokenize).toHaveBeenCalledWith(
      "x",
      highlightLanguageId("typescript"),
    );
    // A missing or failing native module leaves the code plain.
    expect(tokenizeCode("a\nb", "typescript").lineCount).toBe(2);
  });

  it("styles the tokens of native records per scheme", () => {
    mockTokenize = () => records(1, 0, 2, 1, 3, LINE_END, 5, 0);
    const code = tokenizeCode("ab\ncd", "typescript");
    expect(code.lineCount).toBe(2);
    const [first, second] = HIGHLIGHTS_THEME_STYLES.dark;
    expect(code.highlightLine(0, "dark")).toEqual([
      { content: "a", color: first?.[0], fontStyle: first?.[1] },
      { content: "b", color: second?.[0], fontStyle: second?.[1] },
    ]);
    expect(code.highlightLine(1, "dark")).toEqual([
      { content: "cd", color: first?.[0], fontStyle: first?.[1] },
    ]);
    expect(code.byteLength).toBe(5 * 2 + 8 * 4 + 2 * 4);
  });

  it("uses the first style for an unknown style index", () => {
    mockTokenize = () => records(2, 9999);
    const [first] = HIGHLIGHTS_THEME_STYLES.light;
    expect(tokenizeCode("ab", "typescript").highlightLine(0, "light")).toEqual([
      { content: "ab", color: first?.[0], fontStyle: first?.[1] },
    ]);
  });

  it("keeps a very long line as one plain token", () => {
    const long = "x".repeat(1_001);
    mockTokenize = () => records(500, 1, 1_001, 2);
    expect(tokenizeCode(long, "typescript").highlightLine(0, "light")).toEqual([
      { content: long, color: null, fontStyle: null },
    ]);
  });
});

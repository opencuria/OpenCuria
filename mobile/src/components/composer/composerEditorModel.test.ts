import { describe, expect, it } from "vitest";
import { ComposerEditorModel } from "./composerEditorModel";

describe("ComposerEditorModel", () => {
  it("starts with the caret at the end of the draft", () => {
    const model = new ComposerEditorModel("hello");
    expect(model.selection).toEqual({ start: 5, end: 5 });
  });

  it("takes a native edit and puts the caret after it", () => {
    const model = new ComposerEditorModel("hello");
    const change = model.edit("hello!");
    expect(change).toEqual({
      draft: "hello!",
      selection: { start: 6, end: 6 },
      caret: null,
    });
  });

  it("tells a host reset from the echo of a native edit", () => {
    const model = new ComposerEditorModel("hi");
    model.select({ start: 1, end: 1 });
    expect(model.follow("hi there")).toBe(false);
    expect(model.draft).toBe("hi there");
    model.replace("", { start: 0, end: 0 });
    expect(model.follow("prefill")).toBe(true);
    expect(model.selection).toEqual({ start: 7, end: 7 });
  });
});

import { describe, expect, it } from "vitest";

import { nonEmpty } from "../src/text";

describe("nonEmpty", () => {
  it("keeps text and treats empty or absent text as not given", () => {
    expect(nonEmpty("main")).toBe("main");
    expect(nonEmpty(" ")).toBe(" ");
    expect(nonEmpty("")).toBeUndefined();
    expect(nonEmpty(null)).toBeUndefined();
    expect(nonEmpty(undefined)).toBeUndefined();
  });
});

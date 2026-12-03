import { describe, expect, it } from "vitest";

import { isRecord } from "../src/records";

describe("isRecord", () => {
  it("accepts plain objects only", () => {
    expect(isRecord({ path: "/workspace" })).toBe(true);
    expect(isRecord({})).toBe(true);
    expect(isRecord([])).toBe(false);
    expect(isRecord(null)).toBe(false);
    expect(isRecord("text")).toBe(false);
    expect(isRecord(undefined)).toBe(false);
  });
});

import { afterEach, describe, expect, it, vi } from "vitest";
import { newDraftKey } from "./pluginDraft";

afterEach(() => {
  vi.useRealTimers();
});

describe("newDraftKey", () => {
  it("gives every new draft its own route-safe key, also within one millisecond", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-07T08:00:00Z"));
    const keys = [newDraftKey(), newDraftKey(), newDraftKey()];
    expect(new Set(keys).size).toBe(3);
    for (const key of keys) expect(key).toMatch(/^[0-9a-z]+$/);
  });

  it("starts with the creation time", () => {
    vi.useFakeTimers();
    const now = new Date("2026-12-07T08:00:00Z");
    vi.setSystemTime(now);
    expect(newDraftKey().startsWith(now.getTime().toString(36))).toBe(true);
  });
});

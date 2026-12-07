import { describe, expect, it } from "vitest";
import { count, firstText, formatDate, formatRelative } from "./format";

describe("count", () => {
  it("uses the singular for exactly one and a plural otherwise", () => {
    expect(count(1, "skill")).toBe("1 skill");
    expect(count(0, "skill")).toBe("0 skills");
    expect(count(2, "skill")).toBe("2 skills");
    expect(count(3, "entry", "entries")).toBe("3 entries");
    expect(count(1, "entry", "entries")).toBe("1 entry");
  });
});

describe("firstText", () => {
  it("picks the first text that is not empty", () => {
    expect(firstText(null, "", undefined, "Ada", "id-7")).toBe("Ada");
    expect(firstText("", null)).toBeUndefined();
    expect(firstText()).toBeUndefined();
  });
});

describe("formatDate", () => {
  it("shows a calendar date with the year", () => {
    const text = formatDate("2026-11-04T12:00:00Z");
    expect(text).toContain("2026");
    expect(text).toMatch(/Nov/);
    expect(text).toMatch(/\b4\b/);
  });

  it("shows a dash for a missing or unreadable timestamp", () => {
    expect(formatDate(null)).toBe("—");
    expect(formatDate(undefined)).toBe("—");
    expect(formatDate("")).toBe("—");
    expect(formatDate("not a date")).toBe("—");
  });
});

describe("formatRelative", () => {
  const now = Date.parse("2026-12-07T12:00:00Z");
  const ago = (ms: number) => new Date(now - ms).toISOString();

  it("says how long ago, from seconds up to days", () => {
    expect(formatRelative(ago(59_000), "Never", now)).toBe("Just now");
    expect(formatRelative(ago(60_000), "Never", now)).toBe("1m ago");
    expect(formatRelative(ago(59 * 60_000), "Never", now)).toBe("59m ago");
    expect(formatRelative(ago(3_600_000), "Never", now)).toBe("1h ago");
    expect(formatRelative(ago(23 * 3_600_000), "Never", now)).toBe("23h ago");
    expect(formatRelative(ago(86_400_000), "Never", now)).toBe("1d ago");
    expect(formatRelative(ago(29 * 86_400_000), "Never", now)).toBe("29d ago");
  });

  it("shows the date from a month on and treats the future as now", () => {
    const old = ago(30 * 86_400_000);
    expect(formatRelative(old, "Never", now)).toBe(formatDate(old));
    expect(formatRelative(ago(-5 * 60_000), "Never", now)).toBe("Just now");
  });

  it("shows the fallback for a missing or unreadable timestamp", () => {
    expect(formatRelative(null)).toBe("Never");
    expect(formatRelative(undefined, "Not used yet")).toBe("Not used yet");
    expect(formatRelative("soon", "Not used yet", now)).toBe("Not used yet");
  });
});

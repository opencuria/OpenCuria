import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { availableAgain, noticeSegments } from "../src/runNoticeText";

describe("noticeSegments", () => {
  it("keeps a notice without an address in one piece", () => {
    expect(noticeSegments("Rate limited")).toEqual([{ text: "Rate limited" }]);
  });

  it("links an address and leaves the punctuation around it alone", () => {
    const usage = "https://chatgpt.com/settings/usage";
    expect(noticeSegments(`Usage: ${usage}`)).toEqual([
      { text: "Usage: " },
      { text: usage, href: usage },
    ]);
    expect(noticeSegments(`See (${usage}). Then retry.`)).toEqual([
      { text: "See (" },
      { text: usage, href: usage },
      { text: "). Then retry." },
    ]);
  });

  it("links nothing but https addresses", () => {
    const text = "javascript:alert(1) http://example.com https://";
    expect(noticeSegments(text)).toEqual([{ text }]);
  });
});

describe("availableAgain", () => {
  beforeEach(() => {
    vi.stubEnv("TZ", "Europe/Berlin");
  });
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  // Wednesday, 18 Nov 2026, 15:00 in Berlin.
  const now = new Date("2026-11-18T14:00:00Z");

  it.each([
    ["the same day", "2026-11-18T17:40:00Z", /: Today, 0?(18|6):40/],
    // Still the 18th in UTC, already the 19th for the reader.
    ["the next day", "2026-11-18T23:40:00Z", /: Tomorrow, (00|12):40/],
    ["later in the week", "2026-11-21T08:05:00Z", /: Saturday, 0?9:05/],
    ["weeks ahead", "2026-12-03T08:05:00Z", /: Dec 3, 0?9:05/],
  ])("names %s in local time", (_when, retryAt, expected) => {
    expect(availableAgain(retryAt, now)).toMatch(expected);
  });

  it("drops the time once it has passed", () => {
    expect(availableAgain("2026-11-18T14:00:00Z", now)).toBe("Available again");
  });

  it("says nothing about a time it cannot read", () => {
    expect(availableAgain("soon", now)).toBe("");
  });
});

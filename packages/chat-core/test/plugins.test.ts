import { describe, expect, it } from "vitest";
import { canTogglePlugin } from "../src/plugins";

describe("plugin availability", () => {
  const plugin = { enabled: true, published: true, org_enabled: false };

  it("only releases published, enabled shared plugins but always allows withdrawing", () => {
    expect(canTogglePlugin(plugin)).toBe(true);
    expect(canTogglePlugin({ ...plugin, enabled: false })).toBe(false);
    expect(
      canTogglePlugin({ ...plugin, enabled: false, org_enabled: true }),
    ).toBe(true);
    expect(canTogglePlugin({ ...plugin, scope: "personal" })).toBe(false);
  });
});

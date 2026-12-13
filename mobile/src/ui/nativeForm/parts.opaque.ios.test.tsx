import { PROMINENT_STYLE, QUICK_ACTION_STYLE } from "./parts.ios";

// Before iOS 26 (no liquid glass); the flag is read when the module loads.
jest.mock("expo-glass-effect", () => ({ isLiquidGlassAvailable: () => false }));

describe("parts (iOS before liquid glass)", () => {
  it("draws floating controls with bordered styles", () => {
    expect(QUICK_ACTION_STYLE).toBe("bordered");
    expect(PROMINENT_STYLE).toBe("borderedProminent");
  });
});

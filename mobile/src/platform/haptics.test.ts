import { beforeEach, describe, expect, it, vi } from "vitest";

/**
 * The native module double records `[call, argument]` and answers with a
 * plain promise (a vi.fn would attach its own handlers to a rejection).
 */
const native = vi.hoisted(() => ({
  OS: "ios",
  missing: false,
  calls: [] as [string, string][],
}));
vi.mock("react-native", () => ({
  Platform: {
    get OS() {
      return native.OS;
    },
  },
}));
vi.mock("expo-haptics", () => {
  const call = (name: string) => (argument: string) => {
    native.calls.push([name, argument]);
    return native.missing
      ? Promise.reject(new Error("no native module"))
      : Promise.resolve();
  };
  return {
    AndroidHaptics: {
      Confirm: "confirm",
      Reject: "reject",
      Clock_Tick: "tick",
    },
    ImpactFeedbackStyle: { Light: "light", Medium: "medium" },
    NotificationFeedbackType: { Error: "error" },
    impactAsync: call("impact"),
    notificationAsync: call("notification"),
    performAndroidHapticsAsync: call("android"),
  };
});

const { gestureThresholdHaptic, lightTapHaptic, rejectHaptic } =
  await import("./haptics");

function playAll() {
  gestureThresholdHaptic();
  lightTapHaptic();
  rejectHaptic();
}

beforeEach(() => {
  native.OS = "ios";
  native.missing = false;
  native.calls = [];
});

describe("haptics", () => {
  it("plays the iOS feedback of each moment", () => {
    playAll();
    expect(native.calls).toEqual([
      ["impact", "medium"],
      ["impact", "light"],
      ["notification", "error"],
    ]);
  });

  it("plays the Android pattern of each moment", () => {
    native.OS = "android";
    playAll();
    expect(native.calls).toEqual([
      ["android", "confirm"],
      ["android", "tick"],
      ["android", "reject"],
    ]);
  });

  it("drops the rejection of a build without the native module", async () => {
    const unhandled = vi.fn();
    process.on("unhandledRejection", unhandled);
    native.missing = true;
    expect(playAll).not.toThrow();
    native.OS = "android";
    expect(playAll).not.toThrow();
    await new Promise((resolve) => setTimeout(resolve, 10));
    process.off("unhandledRejection", unhandled);
    expect(native.calls).toHaveLength(6);
    expect(unhandled).not.toHaveBeenCalled();
  });
});

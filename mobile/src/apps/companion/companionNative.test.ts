import { describe, expect, it, vi } from "vitest";

/** The app runtime's native module, or none in a build without it. */
const runtime = vi.hoisted(() => ({
  module: null as Record<string, unknown> | null,
}));
vi.mock("expo", () => ({
  requireOptionalNativeModule: (name: string) =>
    name === "OpenCuriaAppRuntime" ? runtime.module : null,
}));

async function load(module: Record<string, unknown> | null) {
  runtime.module = module;
  vi.resetModules();
  return import("./companionNative");
}

const TRIGGERS = { shake: false, threeFingerPress: true, button: true };

describe("companionNative without the app runtime", () => {
  it("does nothing, answers defaults and refuses to record", async () => {
    const native = await load(null);
    expect(() => {
      native.companionReady();
      native.setCompanionTouchMode("all", [[0, 0, 10, 10]]);
    }).not.toThrow();
    await expect(native.reloadOpenApp()).resolves.toBeUndefined();
    await expect(native.closeOpenAppFromCompanion()).resolves.toBeUndefined();
    await expect(native.menuTriggers()).resolves.toEqual(
      native.DEFAULT_MENU_TRIGGERS,
    );
    await expect(native.setMenuTrigger("shake", false)).resolves.toEqual(
      native.DEFAULT_MENU_TRIGGERS,
    );
    await expect(native.startAppObservation("r1")).rejects.toThrow(
      "This build of OpenCuria cannot record apps.",
    );
    await expect(native.captureAppFrame("r1", 0, null)).rejects.toThrow(
      "This build of OpenCuria cannot record apps.",
    );
    await expect(native.stopAppObservation()).resolves.toBeUndefined();
    await expect(native.recentAppEvents(0)).resolves.toEqual([]);
  });

  it.each([
    "onCompanionOpen",
    "onAppTouch",
    "onAppEvent",
    "onAppCoverChange",
  ] as const)(
    "answers %s with a subscription that does nothing",
    async (on) => {
      for (const module of [null, { companionReady: () => undefined }]) {
        const native = await load(module);
        const listener = vi.fn();
        expect(() => {
          native[on](listener).remove();
        }).not.toThrow();
        expect(listener).not.toHaveBeenCalled();
      }
    },
  );
});

describe("companionNative with the app runtime", () => {
  it("refuses to record with an app runtime that cannot observe apps", async () => {
    const older = await load({ companionReady: () => undefined });
    await expect(older.startAppObservation("r1")).rejects.toThrow(
      "This build of OpenCuria cannot record apps.",
    );
    await expect(older.captureAppFrame("r1", 0, null)).rejects.toThrow(
      "This build of OpenCuria cannot record apps.",
    );
  });

  it("sends touch regions flattened and rounded", async () => {
    const setCompanionTouchMode = vi.fn();
    const native = await load({ setCompanionTouchMode });
    native.setCompanionTouchMode("regions", [
      [0.4, 10.6, 100.5, 20],
      [5, 6, 7, 8],
    ]);
    native.setCompanionTouchMode("none");
    expect(setCompanionTouchMode.mock.calls).toEqual([
      ["regions", [0, 11, 101, 20, 5, 6, 7, 8]],
      ["none", []],
    ]);
  });

  it("ignores Android's rejected answer for a closed app", async () => {
    const unhandled = vi.fn();
    process.on("unhandledRejection", unhandled);
    const native = await load({
      setCompanionTouchMode: () => Promise.reject(new Error("No app")),
    });
    native.setCompanionTouchMode("all");
    await new Promise((resolve) => setTimeout(resolve, 10));
    process.off("unhandledRejection", unhandled);
    expect(unhandled).not.toHaveBeenCalled();
  });

  it("reads the menu triggers as a value (Android) or a promise (iOS)", async () => {
    const android = await load({ menuTriggers: () => TRIGGERS });
    await expect(android.menuTriggers()).resolves.toEqual(TRIGGERS);
    const ios = await load({ menuTriggers: () => Promise.resolve(TRIGGERS) });
    await expect(ios.menuTriggers()).resolves.toEqual(TRIGGERS);
  });

  it("switches a trigger and answers the new state", async () => {
    const setMenuTrigger = vi.fn(() => Promise.resolve(TRIGGERS));
    const native = await load({ setMenuTrigger });
    await expect(native.setMenuTrigger("shake", false)).resolves.toEqual(
      TRIGGERS,
    );
    expect(setMenuTrigger).toHaveBeenCalledWith("shake", false);
    // An older runtime without the switch reports what is set.
    const older = await load({ menuTriggers: () => TRIGGERS });
    await expect(older.setMenuTrigger("button", false)).resolves.toEqual(
      TRIGGERS,
    );
  });

  it("forwards the commands of the open app and its observation", async () => {
    const calls: unknown[][] = [];
    const record =
      (name: string, answer?: unknown) =>
      (...args: unknown[]) => {
        calls.push([name, ...args]);
        return Promise.resolve(answer);
      };
    const surface = { width: 1170, height: 2532, platform: "ios" };
    const frame = { unchanged: true, capturedAt: 5 };
    const native = await load({
      companionReady: () => calls.push(["ready"]),
      reloadOpenApp: record("reload"),
      close: record("close"),
      startAppObservation: record("start", surface),
      captureAppFrame: record("capture", frame),
      stopAppObservation: record("stop"),
      recentAppEvents: record("events", [{ t: 1, kind: "log" }]),
    });
    native.companionReady();
    await native.reloadOpenApp();
    await native.closeOpenAppFromCompanion();
    await expect(native.startAppObservation("r1")).resolves.toEqual(surface);
    await expect(native.captureAppFrame("r1", 3, "f2")).resolves.toEqual(frame);
    await native.stopAppObservation();
    await expect(native.recentAppEvents(42)).resolves.toEqual([
      { t: 1, kind: "log" },
    ]);
    expect(calls).toEqual([
      ["ready"],
      ["reload"],
      ["close"],
      ["start", "r1"],
      ["capture", "r1", 3, "f2"],
      ["stop"],
      ["events", 42],
    ]);
  });

  it("subscribes to the companion's native events by name", async () => {
    const remove = vi.fn();
    const addListener = vi.fn(() => ({ remove }));
    const native = await load({ addListener });
    const listener = () => undefined;
    native.onCompanionOpen(listener).remove();
    native.onAppTouch(listener);
    native.onAppEvent(listener);
    native.onAppCoverChange(listener);
    expect(addListener.mock.calls).toEqual([
      ["onCompanionOpen", listener],
      ["onAppTouch", listener],
      ["onAppEvent", listener],
      ["onAppCoverChange", listener],
    ]);
    expect(remove).toHaveBeenCalledTimes(1);
  });
});

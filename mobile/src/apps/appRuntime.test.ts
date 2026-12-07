import { afterEach, describe, expect, it, vi } from "vitest";

/** A native runtime module double; `widget` adds the Android widget call. */
function nativeRuntime(widget: boolean) {
  return {
    open: vi.fn(() => Promise.resolve()),
    clearData: vi.fn(() => Promise.resolve()),
    clearCookies: vi.fn(() => Promise.resolve()),
    close: vi.fn(() => Promise.resolve()),
    ...(widget
      ? {
          updateAppsWidget: vi.fn((snapshot: string) =>
            Promise.resolve(snapshot.length),
          ),
        }
      : {}),
  };
}

/** The module as loaded in a build whose native runtime is `native`. */
async function loadWith(native: ReturnType<typeof nativeRuntime> | null) {
  vi.resetModules();
  const requireOptionalNativeModule = vi.fn(() => native);
  vi.doMock("expo", () => ({ requireOptionalNativeModule }));
  const runtime = await import("./appRuntime");
  expect(requireOptionalNativeModule).toHaveBeenCalledWith(
    "OpenCuriaAppRuntime",
  );
  return runtime;
}

const request = {
  appId: "app-1",
  versionId: "v-1",
  name: "Todo",
  manifest: { id: "m" },
  localAssets: { abc: "file:///document/opencuria-apps/app-1/abc" },
  orientation: "portrait" as const,
};

afterEach(() => {
  vi.doUnmock("expo");
});

describe("appRuntime", () => {
  it("opens an installed app with the request as JSON", async () => {
    const native = nativeRuntime(false);
    const runtime = await loadWith(native);
    expect(runtime.isAppRuntimeAvailable()).toBe(true);
    await runtime.openInstalledApp(request);
    expect(native.open).toHaveBeenCalledWith(JSON.stringify(request));
    await runtime.closeOpenApp();
    await runtime.clearAppRuntimeData("app-1");
    await runtime.clearSharedCookies();
    expect(native.close).toHaveBeenCalledOnce();
    expect(native.clearData).toHaveBeenCalledWith("app-1");
    expect(native.clearCookies).toHaveBeenCalledOnce();
  });

  it("refuses to open apps in a build without the runtime and skips the clean-ups", async () => {
    const runtime = await loadWith(null);
    expect(runtime.isAppRuntimeAvailable()).toBe(false);
    await expect(runtime.openInstalledApp(request)).rejects.toThrow(
      "This build of OpenCuria cannot open apps.",
    );
    await expect(runtime.closeOpenApp()).resolves.toBeUndefined();
    await expect(runtime.clearAppRuntimeData("app-1")).resolves.toBeUndefined();
    await expect(runtime.clearSharedCookies()).resolves.toBeUndefined();
    expect(runtime.isAppsWidgetAvailable()).toBe(false);
    await expect(runtime.updateAppsWidget("{}")).resolves.toBeUndefined();
  });

  it("draws the Android widget only where the runtime has the widget call", async () => {
    const withWidget = nativeRuntime(true);
    const android = await loadWith(withWidget);
    expect(android.isAppsWidgetAvailable()).toBe(true);
    await android.updateAppsWidget('{"apps":[]}');
    expect(withWidget.updateAppsWidget).toHaveBeenCalledWith('{"apps":[]}');

    const ios = await loadWith(nativeRuntime(false));
    expect(ios.isAppsWidgetAvailable()).toBe(false);
    await expect(ios.updateAppsWidget("{}")).resolves.toBeUndefined();
  });
});

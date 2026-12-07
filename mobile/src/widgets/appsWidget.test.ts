import { afterEach, describe, expect, it, vi } from "vitest";
import type { AppsWidgetSnapshot } from "./appsWidgetSnapshot";

const snapshot: AppsWidgetSnapshot = {
  status: "ready",
  apps: [
    {
      id: "a",
      name: "Todo",
      url: "opencuria://apps/a",
      isNew: false,
      order: 0,
    },
  ],
  appsUrl: "opencuria://apps",
};

afterEach(() => {
  vi.resetModules();
  vi.doUnmock("expo");
  vi.doUnmock("expo-widgets");
  vi.doUnmock("./AppsWidgetLayout");
  vi.doUnmock("react-native");
  vi.doUnmock("../apps/appRuntime");
});

/** The iOS target in a build with (`widgets`) or without expo-widgets. */
async function iosTarget(widgets: boolean, directory: string | null) {
  vi.resetModules();
  const updateSnapshot = vi.fn();
  vi.doMock("expo", () => ({
    requireOptionalNativeModule: (name: string) =>
      widgets && name === "ExpoWidgets" ? {} : null,
  }));
  vi.doMock("expo-widgets", () => ({ widgetsDirectory: directory }));
  vi.doMock("./AppsWidgetLayout", () => ({ AppsWidget: { updateSnapshot } }));
  const { appsWidget } = await import("./appsWidget");
  return { appsWidget, updateSnapshot };
}

/** The Android target on `os` with a runtime that has (`widget`) the widget call. */
async function androidTarget(os: string, widget: boolean) {
  vi.resetModules();
  const updateAppsWidget = vi.fn((json: string) =>
    Promise.resolve(json.length),
  );
  vi.doMock("react-native", () => ({ Platform: { OS: os } }));
  vi.doMock("../apps/appRuntime", () => ({
    isAppsWidgetAvailable: () => widget,
    updateAppsWidget,
  }));
  const { appsWidget } = await import("./appsWidget.android");
  return { appsWidget, updateAppsWidget };
}

describe("appsWidget on iOS", () => {
  it("publishes through the expo-widgets layout and keeps icons in the App Group", async () => {
    const { appsWidget, updateSnapshot } = await iosTarget(
      true,
      "file:///group",
    );
    expect(appsWidget.available).toBe(true);
    expect((await appsWidget.iconDirectory())?.uri).toBe(
      "file:///group/opencuria-apps",
    );
    await appsWidget.publish(snapshot);
    expect(updateSnapshot).toHaveBeenCalledWith(snapshot);
  });

  it("has no widget and no icon place in a build without expo-widgets", async () => {
    const { appsWidget } = await iosTarget(false, null);
    expect(appsWidget.available).toBe(false);
    expect(await appsWidget.iconDirectory()).toBeNull();
  });
});

describe("appsWidget on Android", () => {
  it("hands the native widget the snapshot as JSON and keeps icons in the documents", async () => {
    const { appsWidget, updateAppsWidget } = await androidTarget(
      "android",
      true,
    );
    expect(appsWidget.available).toBe(true);
    expect((await appsWidget.iconDirectory())?.uri).toBe(
      "file:///document/opencuria-widget-icons",
    );
    await appsWidget.publish(snapshot);
    expect(updateAppsWidget).toHaveBeenCalledWith(JSON.stringify(snapshot));
  });

  it("is unavailable without the runtime's widget or off Android", async () => {
    expect((await androidTarget("android", false)).appsWidget.available).toBe(
      false,
    );
    expect((await androidTarget("ios", true)).appsWidget.available).toBe(false);
  });
});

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

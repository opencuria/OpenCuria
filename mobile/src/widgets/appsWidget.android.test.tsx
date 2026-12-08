import type { AppsWidgetSnapshot } from "./appsWidgetSnapshot";

const mockRuntime = {
  available: true,
  update: jest.fn<Promise<void>, [string]>(),
};
jest.mock("../apps/appRuntime", () => ({
  isAppsWidgetAvailable: () => mockRuntime.available,
  updateAppsWidget: (snapshot: string) => mockRuntime.update(snapshot),
}));
jest.mock("expo-file-system", () => ({
  Paths: { document: "file:///documents" },
  Directory: class {
    readonly uri: string;
    constructor(parent: string, name: string) {
      this.uri = `${parent}/${name}`;
    }
  },
}));

const snapshot: AppsWidgetSnapshot = {
  status: "ready",
  apps: [
    { id: "a", name: "Todo", url: "opencuria://apps/a", isNew: true, order: 0 },
  ],
  appsUrl: "opencuria://apps",
};

/** The Android target, loaded fresh with or without the native widget. */
function androidTarget(available: boolean) {
  mockRuntime.available = available;
  let target: typeof import("./appsWidget").appsWidget | undefined;
  jest.isolateModules(() => {
    target =
      jest.requireActual<typeof import("./appsWidget")>(
        "./appsWidget",
      ).appsWidget;
  });
  if (!target) throw new Error("appsWidget did not load");
  return target;
}

describe("appsWidget on Android", () => {
  it("hands the native widget the snapshot as JSON", async () => {
    mockRuntime.update.mockResolvedValue(undefined);
    const widget = androidTarget(true);
    expect(widget.available).toBe(true);
    await widget.publish(snapshot);
    expect(mockRuntime.update).toHaveBeenCalledWith(JSON.stringify(snapshot));
  });

  it("keeps icons in the app's own documents, which the widget reads", async () => {
    const widget = androidTarget(true);
    expect(await widget.iconDirectory()).toEqual({
      uri: "file:///documents/opencuria-widget-icons",
    });
  });

  it("has no widget in a build without the native module", () => {
    expect(androidTarget(false).available).toBe(false);
  });

  it("passes a failed native update on", async () => {
    mockRuntime.update.mockRejectedValue(new Error("widget gone"));
    await expect(androidTarget(true).publish(snapshot)).rejects.toThrow(
      "widget gone",
    );
  });
});

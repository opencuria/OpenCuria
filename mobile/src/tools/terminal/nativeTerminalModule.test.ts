import { afterEach, describe, expect, it, vi } from "vitest";

/** A view config lookup like Expo's `globalThis.expo.getViewConfig`. */
type ViewConfigLookup = (name: string) => unknown;

function NativeTerminalView() {
  return null;
}

/** The module as loaded in a build where Expo answers like `expo`. */
async function loadWith(options: {
  expo?: { getViewConfig?: ViewConfigLookup | string };
  requireNativeView?: () => unknown;
}) {
  vi.resetModules();
  vi.stubGlobal("expo", options.expo);
  const requireNativeView = vi.fn(
    options.requireNativeView ?? (() => NativeTerminalView),
  );
  vi.doMock("expo", () => ({ requireNativeView }));
  const module = await import("./nativeTerminalModule");
  return { module, requireNativeView };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.doUnmock("expo");
});

describe("resolveNativeTerminalSurfaceView", () => {
  it("resolves the libghostty view once when Expo knows its config", async () => {
    const getViewConfig = vi.fn((name: string) => ({ name }));
    const { module, requireNativeView } = await loadWith({
      expo: { getViewConfig },
    });
    expect(module.resolveNativeTerminalSurfaceView()).toBe(NativeTerminalView);
    expect(module.hasNativeTerminalSurface()).toBe(true);
    expect(getViewConfig).toHaveBeenCalledWith("OpenCuriaTerminalSurface");
    expect(requireNativeView).toHaveBeenCalledTimes(1);
    expect(requireNativeView).toHaveBeenCalledWith("OpenCuriaTerminalSurface");
  });

  it("has no view outside Expo or without a config lookup", async () => {
    const outside = await loadWith({});
    expect(outside.module.resolveNativeTerminalSurfaceView()).toBeNull();
    const noLookup = await loadWith({ expo: { getViewConfig: "missing" } });
    expect(noLookup.module.hasNativeTerminalSurface()).toBe(false);
    expect(noLookup.requireNativeView).not.toHaveBeenCalled();
  });

  it("has no view when the build lacks the native module", async () => {
    const { module, requireNativeView } = await loadWith({
      expo: { getViewConfig: () => null },
    });
    expect(module.resolveNativeTerminalSurfaceView()).toBeNull();
    expect(requireNativeView).not.toHaveBeenCalled();
  });

  it("has no view where Expo's polyfill throws for the lookup", async () => {
    const { module } = await loadWith({
      expo: {
        getViewConfig: () => {
          throw new Error("Method not implemented");
        },
      },
    });
    expect(module.resolveNativeTerminalSurfaceView()).toBeNull();
  });

  it("remembers a failed resolution instead of trying again", async () => {
    const { module, requireNativeView } = await loadWith({
      expo: { getViewConfig: () => ({}) },
      requireNativeView: () => {
        throw new Error("View not registered");
      },
    });
    expect(module.resolveNativeTerminalSurfaceView()).toBeNull();
    expect(module.resolveNativeTerminalSurfaceView()).toBeNull();
    expect(requireNativeView).toHaveBeenCalledTimes(1);
  });
});

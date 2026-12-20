import { Platform } from "react-native";
import { act, renderHook } from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import { showToast } from "../../ui/toast";
import { DESKTOP_KEYS } from "./desktopKeys";
import { useDesktopViewer } from "./desktopSession";
import { testViewport } from "./desktopViewport.fixtures";
import { fakeClient } from "./desktopClient.fixtures";
import {
  desktopMenu,
  useArea,
  useFramebuffer,
  useFullscreenReport,
  usePointerMirror,
  useScreenBox,
  useZoom,
  type MenuParts,
} from "./useDesktopPanel";
import { keyCommand, NO_MODIFIERS } from "./viewerBridge";

jest.mock("expo-clipboard", () => ({
  getStringAsync: jest.fn(() => Promise.resolve("from phone")),
  setStringAsync: jest.fn(() => Promise.resolve(true)),
}));
jest.mock("../../ui/toast", () => ({ showToast: jest.fn() }));
jest.mock("expo-crypto", () => ({
  randomUUID: () => "11111111-2222-4333-8444-555555555555",
}));

const toast = jest.mocked(showToast);

async function flush() {
  for (let index = 0; index < 4; index += 1)
    await act(async () => {
      await Promise.resolve();
    });
}

/** Lets work scheduled on the UI thread (a mocked frame) run. */
function nextFrame() {
  act(() => {
    jest.advanceTimersByTime(20);
  });
}

beforeEach(() => {
  jest.useFakeTimers({ doNotFake: ["queueMicrotask"] });
  jest.clearAllMocks();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("useFramebuffer", () => {
  it("starts at the default size and takes the workspace's desktop size", async () => {
    const fake = fakeClient();
    const { result, unmount } = renderHook(() =>
      useFramebuffer(fake.client, "ws"),
    );
    expect(result.current[0]).toEqual({ width: 1920, height: 1080 });
    await flush();
    expect(result.current[0]).toEqual({ width: 1280, height: 720 });
    const signal = fake.workspaces.get.mock.calls[0]?.[1];
    expect(signal?.aborted).toBe(false);
    unmount();
    expect(signal?.aborted).toBe(true);
  });

  it("keeps the default size when the workspace cannot be read", async () => {
    const fake = fakeClient();
    fake.workspaces.get.mockRejectedValueOnce(new Error("offline"));
    const { result } = renderHook(() => useFramebuffer(fake.client, "ws"));
    await flush();
    expect(result.current[0]).toEqual({ width: 1920, height: 1080 });
  });
});

describe("usePointerMirror", () => {
  it("starts in the middle and keeps the pointer on a resized framebuffer", () => {
    const viewport = testViewport();
    const { result, rerender } = renderHook(
      ({ fb }: { fb: { width: number; height: number } }) =>
        usePointerMirror(viewport, fb),
      { initialProps: { fb: { width: 1000, height: 800 } } },
    );
    expect(result.current).toMatchObject({ x: 500, y: 400 });
    rerender({ fb: { width: 400, height: 300 } });
    expect(result.current).toMatchObject({ x: 399, y: 299 });
    expect(viewport.fb.get()).toEqual({ width: 400, height: 300 });
    expect(viewport.pointerX.get()).toBe(399);
  });
});

describe("useZoom", () => {
  it("fits a zoomed view back to the screen", () => {
    const viewport = testViewport();
    viewport.zoom.set(2);
    viewport.panX.set(100);
    const { result } = renderHook(() => useZoom(viewport));
    act(() => {
      result.current.setZoomLevel(2);
    });
    act(() => {
      result.current.fitToScreen();
    });
    nextFrame();
    act(() => {
      jest.advanceTimersByTime(300);
    });
    expect(result.current.zoomLevel).toBe(1);
    expect(viewport.zoom.get()).toBe(1);
    expect(viewport.panX.get()).toBe(0);
  });
});

describe("useScreenBox", () => {
  it("keeps showing the same part of a zoomed view when the box resizes", () => {
    const viewport = testViewport();
    viewport.zoom.set(2);
    viewport.panX.set(100);
    viewport.panY.set(50);
    const { rerender } = renderHook(
      ({ box }: { box: { width: number; height: number } }) => {
        useScreenBox(viewport, box);
      },
      { initialProps: { box: { width: 500, height: 400 } } },
    );
    nextFrame();
    rerender({ box: { width: 250, height: 200 } });
    nextFrame();
    expect(viewport.box.get()).toEqual({ width: 250, height: 200 });
    expect(viewport.panX.get()).toBe(50);
    expect(viewport.panY.get()).toBe(25);
  });

  it("does not move the pan when the box had no size yet", () => {
    const viewport = testViewport(
      { width: 1000, height: 800 },
      {
        width: 0,
        height: 0,
      },
    );
    viewport.panX.set(10);
    renderHook(() => {
      useScreenBox(viewport, { width: 300, height: 200 });
    });
    nextFrame();
    expect(viewport.box.get()).toEqual({ width: 300, height: 200 });
    expect(viewport.panX.get()).toBe(10);
  });
});

describe("useArea", () => {
  it("follows the laid-out size and keeps an unchanged one", () => {
    const { result } = renderHook(() => useArea());
    const layout = (width: number, height: number) => {
      act(() => {
        result.current.onLayout({
          nativeEvent: { layout: { x: 0, y: 0, width, height } },
        });
      });
    };
    layout(390, 700);
    const first = result.current.area;
    expect(first).toEqual({ width: 390, height: 700 });
    layout(390, 700);
    expect(result.current.area).toBe(first);
  });
});

describe("useFullscreenReport", () => {
  it("reports full screen while it lasts", () => {
    const onChange = jest.fn();
    const { rerender, unmount } = renderHook(
      ({ fullscreen }: { fullscreen: boolean }) => {
        useFullscreenReport(fullscreen, onChange);
      },
      { initialProps: { fullscreen: false } },
    );
    expect(onChange).not.toHaveBeenCalled();
    rerender({ fullscreen: true });
    expect(onChange).toHaveBeenLastCalledWith(true);
    rerender({ fullscreen: false });
    expect(onChange).toHaveBeenLastCalledWith(false);
    rerender({ fullscreen: true });
    unmount();
    expect(onChange.mock.calls).toEqual([[true], [false], [true], [false]]);
  });
});

describe("desktopMenu", () => {
  async function menu(overrides: Partial<MenuParts> = {}, wanted = true) {
    const fake = fakeClient();
    const rendered = renderHook(() =>
      useDesktopViewer(fake.client, "ws", wanted),
    );
    await flush();
    const viewer = rendered.result.current;
    const coordinator = {
      close: jest.spyOn(viewer.coordinator, "close").mockResolvedValue(true),
      acquire: jest
        .spyOn(viewer.coordinator, "acquire")
        .mockResolvedValue(undefined),
    };
    const parts: MenuParts = {
      client: fake.client,
      workspaceId: "ws",
      inject: jest.fn(),
      viewer,
      canControl: true,
      connected: true,
      zoomLevel: 2,
      fitToScreen: jest.fn(),
      retry: jest.fn(),
      dismissKeyboard: jest.fn(),
      openLogins: jest.fn(),
      ...overrides,
    };
    return { ...desktopMenu(parts), parts, fake, coordinator };
  }

  it("offers what the desktop's state allows", async () => {
    expect(
      (await menu()).actions.map((action) => [action.id, action.disabled]),
    ).toEqual([
      ["paste", false],
      ["copy", false],
      ["logins", false],
      ["fit", false],
      ["reconnect", false],
      ["stop", undefined],
    ]);
    const idle = await menu(
      { canControl: false, connected: false, zoomLevel: 1 },
      false,
    );
    expect(idle.actions.map((action) => [action.id, action.disabled])).toEqual([
      ["paste", true],
      ["copy", true],
      ["logins", true],
      ["fit", true],
      ["reconnect", true],
      ["start", undefined],
    ]);
  });

  it("pastes the phone's clipboard into the desktop with Ctrl+V", async () => {
    const { onSelect, parts, fake } = await menu();
    onSelect("paste");
    await flush();
    expect(fake.desktop.writeClipboard).toHaveBeenCalledWith(
      "ws",
      "from phone",
    );
    expect(parts.inject).toHaveBeenCalledWith(
      keyCommand(DESKTOP_KEYS.v, { ...NO_MODIFIERS, ctrl: true }),
    );
  });

  it("says when there is nothing to paste or pasting fails", async () => {
    jest.mocked(Clipboard.getStringAsync).mockResolvedValueOnce("");
    const empty = await menu();
    empty.onSelect("paste");
    await flush();
    expect(toast).toHaveBeenLastCalledWith({
      title: "Clipboard is empty",
      tone: "info",
    });
    expect(empty.fake.desktop.writeClipboard).not.toHaveBeenCalled();
    const failing = await menu();
    failing.fake.desktop.writeClipboard.mockRejectedValueOnce(new Error("x"));
    failing.onSelect("paste");
    await flush();
    expect(toast).toHaveBeenLastCalledWith({
      title: "Paste failed",
      message: "Unable to write to the desktop clipboard.",
      tone: "error",
    });
    expect(failing.parts.inject).not.toHaveBeenCalled();
  });

  it("copies the desktop's clipboard to the phone", async () => {
    const copy = await menu();
    copy.onSelect("copy");
    await flush();
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith("from desktop");
    expect(toast).toHaveBeenLastCalledWith({
      title: "Copied from desktop",
      tone: "success",
    });
    copy.fake.desktop.readClipboard.mockResolvedValueOnce({ text: "" });
    copy.onSelect("copy");
    await flush();
    expect(toast).toHaveBeenLastCalledWith({
      title: "Desktop clipboard is empty",
      tone: "info",
    });
    copy.fake.desktop.readClipboard.mockRejectedValueOnce(new Error("x"));
    copy.onSelect("copy");
    await flush();
    expect(toast).toHaveBeenLastCalledWith({
      title: "Copy failed",
      message: "Unable to read the desktop clipboard.",
      tone: "error",
    });
  });

  it("leaves the copy confirmation to Android 13 and later", async () => {
    const os = Platform.OS;
    const version = Platform.Version;
    Object.defineProperty(Platform, "OS", {
      value: "android",
      configurable: true,
    });
    Object.defineProperty(Platform, "Version", {
      value: 34,
      configurable: true,
    });
    try {
      (await menu()).onSelect("copy");
      await flush();
      expect(Clipboard.setStringAsync).toHaveBeenCalledWith("from desktop");
      expect(toast).not.toHaveBeenCalled();
    } finally {
      Object.defineProperty(Platform, "OS", { value: os, configurable: true });
      Object.defineProperty(Platform, "Version", {
        value: version,
        configurable: true,
      });
    }
  });

  it("opens the logins after closing the keyboard", async () => {
    const { onSelect, parts } = await menu();
    onSelect("logins");
    expect(parts.dismissKeyboard).toHaveBeenCalledTimes(1);
    expect(parts.openLogins).toHaveBeenCalledTimes(1);
  });

  it("fits, reconnects, stops after closing the keyboard and starts", async () => {
    const running = await menu();
    running.onSelect("fit");
    running.onSelect("reconnect");
    running.onSelect("stop");
    running.onSelect("unknown");
    expect(running.parts.fitToScreen).toHaveBeenCalledTimes(1);
    expect(running.parts.retry).toHaveBeenCalledTimes(1);
    expect(running.parts.dismissKeyboard).toHaveBeenCalledTimes(1);
    expect(running.coordinator.close).toHaveBeenCalledWith("ws");
    const stopped = await menu({}, false);
    stopped.onSelect("start");
    expect(stopped.coordinator.acquire).toHaveBeenCalledWith("ws");
  });
});

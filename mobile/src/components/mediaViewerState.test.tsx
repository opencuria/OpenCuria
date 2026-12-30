import { Alert, Platform, Share } from "react-native";
import { act, renderHook } from "@testing-library/react-native";
import * as Sharing from "expo-sharing";
import type { VisualSurface } from "@opencuria/chat-core/visualRecorder";
import { MEBIBYTE } from "@opencuria/chat-core/workspaceFiles";
import type { MarkdownMedia } from "./markdownMedia";
import {
  shareMedia,
  useViewerMedia,
  useViewerRecording,
  useViewerSync,
  useViewerValues,
  type ViewerSize,
} from "./mediaViewerState";
import type { ChatMediaResolver } from "./useWorkspaceMedia";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("expo-sharing", () => ({
  isAvailableAsync: jest.fn(() => Promise.resolve(true)),
  shareAsync: jest.fn(() => Promise.resolve()),
}));

/** The surface the running recording shows for the picture, if any. */
const mockSurface: { current: VisualSurface | null } = { current: null };
jest.mock("../voice/useRecordingSurface", () => ({
  useRecordingSurface: (spec: unknown) => (spec ? mockSurface.current : null),
}));
/** The picture files' own pixel size. */
jest.mock("./useImageSize", () => ({
  useImageSize: (uri: string | null) =>
    uri ? { width: 800, height: 600 } : null,
}));

const image = (path: string): MarkdownMedia => ({
  kind: "image",
  path,
  label: path.slice(1),
});
const pictures = Array.from({ length: 12 }, (_, index) =>
  image(`/p${String(index)}.png`),
);

/** Files of 20 MiB: above the autoload size, they wait for a tap. */
function largeFiles() {
  const describeMedia = jest.fn<
    Promise<{ size: number; thumbnailUrl: string }>,
    [string]
  >(() => Promise.resolve({ size: 20 * MEBIBYTE, thumbnailUrl: "" }));
  const resolve: ChatMediaResolver = Object.assign(
    jest.fn((path: string) => Promise.resolve(`file://${path}`)),
    { describe: describeMedia },
  );
  return { resolve, describeMedia };
}

const flush = async () => {
  for (let step = 0; step < 4; step += 1) await act(() => Promise.resolve());
};

describe("useViewerMedia", () => {
  function viewerMedia(
    index: number,
    resolveMedia: ChatMediaResolver | undefined,
  ) {
    return renderHook(
      (props: { index: number }) =>
        useViewerMedia({
          items: pictures,
          index: props.index,
          resolveMedia,
          scope: "s",
        }),
      { initialProps: { index } },
    );
  }

  it("loads the shown picture, its neighbors and the visible thumbnails", async () => {
    const { resolve, describeMedia } = largeFiles();
    const hook = viewerMedia(5, resolve);
    await flush();
    const described = describeMedia.mock.calls
      .map(([path]: [string]) => path)
      .sort();
    // Thumbnails 1..9 (5 ± 4) include the neighbors 4 and 6.
    expect(described).toEqual(
      [1, 2, 3, 4, 5, 6, 7, 8, 9]
        .map((index) => `/p${String(index)}.png`)
        .sort(),
    );
    // The shown picture loads although it is large; the others wait for a tap.
    expect(hook.result.current.stateOf(pictures[5])).toEqual({
      status: "ready",
      uri: "file:///p5.png",
    });
    expect(hook.result.current.stateOf(pictures[6])?.status).toBe("tap");
  });

  it("loads more thumbnails as their strip scrolls", async () => {
    const { resolve, describeMedia } = largeFiles();
    const hook = viewerMedia(0, resolve);
    await flush();
    expect(describeMedia).not.toHaveBeenCalledWith("/p10.png");
    act(() => {
      hook.result.current.setThumbRange([6, 11]);
    });
    await flush();
    expect(describeMedia).toHaveBeenCalledWith("/p10.png");
  });

  it("loads the neighbors of a picture the thumbnail strip does not show", async () => {
    const { resolve, describeMedia } = largeFiles();
    const hook = viewerMedia(0, resolve);
    await flush();
    describeMedia.mockClear();
    // The strip still shows 0..4 while the viewer jumps to 10.
    hook.rerender({ index: 10 });
    await flush();
    expect(describeMedia.mock.calls.map(([path]) => path).sort()).toEqual([
      "/p10.png",
      "/p11.png",
      "/p9.png",
    ]);
  });

  it("loads only the neighbors of a single picture", async () => {
    const { resolve, describeMedia } = largeFiles();
    renderHook(() =>
      useViewerMedia({
        items: [image("/only.png")],
        index: 0,
        resolveMedia: resolve,
        scope: "s",
      }),
    );
    await flush();
    expect(describeMedia.mock.calls).toEqual([["/only.png"]]);
  });

  it("shows web pictures directly and fails what it cannot load", () => {
    const hook = viewerMedia(0, undefined);
    const { stateOf } = hook.result.current;
    expect(
      stateOf({ kind: "image", uri: "https://x.test/a.png", label: "a" }),
    ).toEqual({
      status: "ready",
      uri: "https://x.test/a.png",
    });
    expect(stateOf({ kind: "image", label: "broken" })).toEqual({
      status: "failed",
    });
    expect(stateOf(pictures[0])).toEqual({ status: "failed" });
    expect(stateOf(undefined)).toBeUndefined();
  });
});

describe("useViewerValues and useViewerSync", () => {
  interface SyncProps {
    size: ViewerSize;
    index: number;
    count: number;
    chrome: boolean;
    naturalSize: ViewerSize | undefined;
  }

  function synced(initialProps: SyncProps) {
    return renderHook(
      (props: SyncProps) => {
        const values = useViewerValues(props.size, props.index, props.count);
        const swiped = useViewerSync({ values, ...props });
        return { values, swiped };
      },
      { initialProps },
    );
  }

  const base: SyncProps = {
    size: { width: 400, height: 800 },
    index: 2,
    count: 5,
    chrome: true,
    naturalSize: { width: 800, height: 600 },
  };

  beforeEach(() => {
    jest.useFakeTimers();
  });
  afterEach(() => {
    jest.useRealTimers();
  });

  it("starts on the shown page with the picture fitted into the viewer", () => {
    const { result } = synced(base);
    const { values } = result.current;
    expect(values.pageX.get()).toBe(-800);
    expect(values.current.get()).toBe(2);
    expect(values.last.get()).toBe(4);
    expect(values.scale.get()).toBe(1);
    expect(values.contentWidth.get()).toBe(400);
    expect(values.contentHeight.get()).toBe(300);
  });

  it("fills the viewer until the picture's size is known", () => {
    const { result } = synced({ ...base, naturalSize: undefined });
    expect(result.current.values.contentWidth.get()).toBe(400);
    expect(result.current.values.contentHeight.get()).toBe(800);
  });

  it("darkens the backdrop while the bars are hidden", () => {
    const hook = synced(base);
    expect(hook.result.current.values.dark.get()).toBe(0);
    hook.rerender({ ...base, chrome: false });
    act(() => {
      jest.advanceTimersByTime(1_000);
    });
    expect(hook.result.current.values.dark.get()).toBe(1);
  });

  it("jumps to a page picked from the thumbnails and resets the zoom", () => {
    const hook = synced(base);
    const { values } = hook.result.current;
    values.scale.set(3);
    values.offsetX.set(40);
    hook.rerender({ ...base, index: 4 });
    expect(values.current.get()).toBe(4);
    expect(values.pageX.get()).toBe(-1600);
    expect(values.scale.get()).toBe(1);
    expect(values.offsetX.get()).toBe(0);
  });

  it("leaves the pager where a swipe moved it", () => {
    const hook = synced(base);
    const { values, swiped } = hook.result.current;
    values.pageX.set(-1210);
    swiped(3);
    hook.rerender({ ...base, index: 3 });
    expect(values.pageX.get()).toBe(-1210);
    // Later jumps move the pager again.
    hook.rerender({ ...base, index: 0 });
    expect(values.pageX.get()).toBe(-0);
  });

  it("leaves the pager alone while fast swipes report their pages in order", () => {
    const hook = synced(base);
    const { values, swiped } = hook.result.current;
    values.pageX.set(-1650);
    swiped(3);
    swiped(4);
    hook.rerender({ ...base, index: 3 });
    hook.rerender({ ...base, index: 4 });
    expect(values.pageX.get()).toBe(-1650);
  });

  it("follows a new viewer size and page count", () => {
    const hook = synced(base);
    const { values } = hook.result.current;
    values.scale.set(2);
    hook.rerender({ ...base, size: { width: 800, height: 400 }, count: 7 });
    expect(values.width.get()).toBe(800);
    expect(values.height.get()).toBe(400);
    expect(values.pageX.get()).toBe(-1600);
    expect(values.scale.get()).toBe(1);
    expect(values.last.get()).toBe(6);
    // 800 x 600 into 800 x 400: fitted by its height.
    expect(values.contentHeight.get()).toBe(400);
  });
});

describe("useViewerRecording", () => {
  function surfaceDouble() {
    const surface = {
      kind: "image" as const,
      active: true,
      pointable: true,
      view: jest.fn(),
      pointer: jest.fn(),
      refresh: jest.fn(),
      hide: jest.fn(),
    };
    mockSurface.current = surface;
    return surface;
  }

  function recording(
    state: { status: "ready"; uri: string } | { status: "failed" },
    size: ViewerSize = { width: 400, height: 800 },
  ) {
    const valuesHook = renderHook(() => useViewerValues(size, 0, 1));
    const values = valuesHook.result.current;
    const hook = renderHook(() =>
      useViewerRecording({ item: pictures[0], state, values, size }),
    );
    return { hook, values };
  }

  afterEach(() => {
    mockSurface.current = null;
  });

  it("points at the tapped spot in the picture's own pixels", () => {
    const surface = surfaceDouble();
    const { hook } = recording({ status: "ready", uri: "file:///p0.png" });
    // 800 x 600 fitted into 400 x 800 lies at y 250..550.
    act(() => {
      hook.result.current.tapped(200, 400);
    });
    expect(surface.pointer.mock.calls).toEqual([
      [{ event: "down", point: { x: 400, y: 300 }, mode: "use" }],
      [{ event: "up", point: { x: 400, y: 300 }, mode: "use" }],
    ]);
  });

  it("follows zoom and pan when pointing", () => {
    const surface = surfaceDouble();
    const { hook, values } = recording({
      status: "ready",
      uri: "file:///p0.png",
    });
    values.scale.set(2);
    act(() => {
      hook.result.current.pointAt("move", { x: 0, y: 400 }, "point");
    });
    expect(surface.pointer).toHaveBeenCalledWith({
      event: "move",
      point: { x: 200, y: 300 },
      mode: "point",
    });
  });

  it("reports the visible part of the shown picture", () => {
    const surface = surfaceDouble();
    recording({ status: "ready", uri: "file:///p0.png" });
    expect(surface.view).toHaveBeenCalledTimes(1);
    expect(surface.view).toHaveBeenCalledWith(undefined);
  });

  it("reports the visible part again once a zoom or pan settles", () => {
    jest.useFakeTimers();
    const surface = surfaceDouble();
    const { values } = recording({ status: "ready", uri: "file:///p0.png" });
    // Under Jest the reaction starts with the first changes (on a device
    // with the mount); let those settle first.
    act(() => {
      values.scale.set(1.5);
    });
    act(() => {
      values.scale.set(2);
    });
    act(() => {
      jest.advanceTimersByTime(1_000);
    });
    const reported = surface.view.mock.calls.length;
    act(() => {
      values.offsetX.set(-50);
    });
    act(() => {
      jest.advanceTimersByTime(200);
    });
    // Another move before the first settled restarts the wait.
    act(() => {
      values.offsetX.set(-100);
    });
    act(() => {
      jest.advanceTimersByTime(200);
    });
    expect(surface.view).toHaveBeenCalledTimes(reported);
    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(surface.view).toHaveBeenCalledTimes(reported + 1);
    // Twice the size (800 x 600 points, the full height fits the viewer),
    // moved left by 100 points: x 300..700, the whole height of the file.
    expect(surface.view).toHaveBeenLastCalledWith([300, 0, 400, 600]);
    jest.useRealTimers();
  });

  it("points nowhere without a recording or a loaded picture", () => {
    const idle = recording({ status: "ready", uri: "file:///p0.png" });
    act(() => {
      idle.hook.result.current.tapped(200, 400);
    });
    expect(idle.hook.result.current.surface).toBeNull();
    const surface = surfaceDouble();
    const failed = recording({ status: "failed" });
    act(() => {
      failed.hook.result.current.tapped(200, 400);
    });
    expect(surface.pointer).not.toHaveBeenCalled();
  });

  it("points nowhere while the viewer has no size yet", () => {
    const surface = surfaceDouble();
    const { hook } = recording(
      { status: "ready", uri: "file:///p0.png" },
      { width: 0, height: 0 },
    );
    act(() => {
      hook.result.current.tapped(0, 0);
    });
    expect(surface.pointer).not.toHaveBeenCalled();
    expect(surface.view).not.toHaveBeenCalled();
  });
});

describe("shareMedia", () => {
  beforeEach(() => {
    jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  });
  afterEach(() => {
    jest.restoreAllMocks();
    jest.mocked(Sharing.shareAsync).mockClear();
  });

  it("shares a loaded workspace picture's file", async () => {
    await shareMedia(image("/a.png"), {
      status: "ready",
      uri: "file:///a.png",
    });
    expect(Sharing.shareAsync).toHaveBeenCalledWith("file:///a.png", {
      dialogTitle: "a.png",
    });
  });

  it("shares nothing before the picture loaded", async () => {
    await shareMedia(image("/a.png"), { status: "loading" });
    expect(Sharing.shareAsync).not.toHaveBeenCalled();
    expect(Alert.alert).not.toHaveBeenCalled();
  });

  it("explains a device without sharing", async () => {
    jest.mocked(Sharing.isAvailableAsync).mockResolvedValueOnce(false);
    await shareMedia(image("/a.png"), {
      status: "ready",
      uri: "file:///a.png",
    });
    expect(Alert.alert).toHaveBeenCalledWith(
      "Can't share image",
      "Sharing is not available on this device.",
    );
  });

  it("shares a web picture's address", async () => {
    const share = jest
      .spyOn(Share, "share")
      .mockResolvedValue({ action: "sharedAction" });
    await shareMedia(
      { kind: "image", uri: "https://x.test/a.png", label: "a" },
      undefined,
    );
    expect(share).toHaveBeenCalledWith({ url: "https://x.test/a.png" });
    // Android shares text.
    jest.replaceProperty(Platform, "OS", "android");
    await shareMedia(
      { kind: "image", uri: "https://x.test/a.png", label: "a" },
      undefined,
    );
    expect(share).toHaveBeenLastCalledWith({ message: "https://x.test/a.png" });
  });

  it("asks to try again when sharing fails without a reason", async () => {
    jest.mocked(Sharing.shareAsync).mockRejectedValueOnce(new Error(""));
    await shareMedia(image("/a.png"), {
      status: "ready",
      uri: "file:///a.png",
    });
    expect(Alert.alert).toHaveBeenCalledWith(
      "Can't share image",
      "Please try again.",
    );
  });
});

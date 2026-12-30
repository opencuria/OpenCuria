import { act, renderHook } from "@testing-library/react-native";
import type {
  VisualSurface,
  VisualSurfaceSpec,
} from "@opencuria/chat-core/visualRecorder";
import { useRecordingSurface } from "./useRecordingSurface";

type Phase = "starting" | "recording" | "finishing";

/** The running recording as the hook sees it: its snapshot and its visual track. */
const mockRecording = {
  snapshot: null as { id: string; phase: Phase } | null,
  active: null as {
    id: string;
    visual: { show: (spec: VisualSurfaceSpec) => VisualSurface };
  } | null,
  listeners: new Set<() => void>(),
};
jest.mock("./voiceRecording", () => {
  const { useSyncExternalStore } = require("react") as typeof import("react");
  const subscribe = (listener: () => void) => {
    mockRecording.listeners.add(listener);
    return () => mockRecording.listeners.delete(listener);
  };
  const snapshot = () => mockRecording.snapshot;
  return {
    activeRecording: () => mockRecording.active,
    useActiveRecording: () => useSyncExternalStore(subscribe, snapshot),
  };
});

/** Starts (or moves) the recording `id` into `phase`; shown surfaces are recorded. */
function record(id: string, phase: Phase = "recording") {
  const shown: {
    spec: VisualSurfaceSpec;
    surface: VisualSurface;
    hide: jest.Mock;
  }[] = [];
  mockRecording.active = {
    id,
    visual: {
      show: (spec) => {
        const hide = jest.fn();
        const surface: VisualSurface = {
          kind: spec.kind,
          active: true,
          pointable: true,
          view: jest.fn(),
          pointer: jest.fn(),
          refresh: jest.fn(),
          hide,
        };
        shown.push({ spec, surface, hide });
        return surface;
      },
    },
  };
  act(() => {
    mockRecording.snapshot = { id, phase };
    for (const listener of [...mockRecording.listeners]) listener();
  });
  return shown;
}

function stopRecording() {
  mockRecording.active = null;
  act(() => {
    mockRecording.snapshot = null;
    for (const listener of [...mockRecording.listeners]) listener();
  });
}

const picture = (path: string, width = 800): VisualSurfaceSpec => ({
  kind: "image",
  path,
  width,
  height: 600,
});

function surfaceOf(spec: VisualSurfaceSpec | null) {
  return renderHook(
    (props: { spec: VisualSurfaceSpec | null }) =>
      useRecordingSurface(props.spec),
    { initialProps: { spec } },
  );
}

afterEach(() => {
  mockRecording.snapshot = null;
  mockRecording.active = null;
  mockRecording.listeners.clear();
});

describe("useRecordingSurface", () => {
  it("shows nothing while no recording runs", () => {
    const hook = surfaceOf(picture("/a.png"));
    expect(hook.result.current).toBeNull();
  });

  it("shows the picture to a running recording and hides it on unmount", () => {
    const shown = record("r1");
    const hook = surfaceOf(picture("/a.png"));
    expect(shown.map(({ spec }) => spec)).toEqual([picture("/a.png")]);
    const [first] = shown;
    expect(hook.result.current).toBe(first?.surface);
    hook.unmount();
    expect(first?.hide).toHaveBeenCalledTimes(1);
  });

  it("starts showing once the microphone records, and stops with the recording", () => {
    const hook = surfaceOf(picture("/a.png"));
    const starting = record("r1", "starting");
    expect(starting).toHaveLength(0);
    expect(hook.result.current).toBeNull();
    const shown = record("r1");
    expect(hook.result.current).toBe(shown[0]?.surface);
    stopRecording();
    expect(shown[0]?.hide).toHaveBeenCalledTimes(1);
    expect(hook.result.current).toBeNull();
  });

  it("shows nothing without a surface spec", () => {
    const shown = record("r1");
    const hook = surfaceOf(null);
    expect(hook.result.current).toBeNull();
    expect(shown).toHaveLength(0);
  });

  it("shows nothing when another recording took over meanwhile", () => {
    record("r1");
    const hook = surfaceOf(null);
    const other = record("r2");
    act(() => {
      mockRecording.snapshot = { id: "r1", phase: "recording" };
      for (const listener of [...mockRecording.listeners]) listener();
    });
    hook.rerender({ spec: picture("/a.png") });
    expect(other).toHaveLength(0);
    expect(hook.result.current).toBeNull();
  });

  it("keeps its surface for the same picture and replaces it for another one", () => {
    const shown = record("r1");
    const hook = surfaceOf(picture("/a.png"));
    hook.rerender({ spec: picture("/a.png") });
    expect(shown).toHaveLength(1);
    hook.rerender({ spec: picture("/a.png", 400) });
    expect(shown).toHaveLength(2);
    expect(shown[0]?.hide).toHaveBeenCalledTimes(1);
    hook.rerender({ spec: picture("/b.png") });
    expect(shown).toHaveLength(3);
    expect(hook.result.current).toBe(shown[2]?.surface);
  });

  it("keeps a file's surface while its text stays the same", () => {
    const shown = record("r1");
    const lines = ["one", "two"];
    const file = (
      text: readonly string[],
      approximate = false,
    ): VisualSurfaceSpec => ({
      kind: "file",
      path: "/notes.md",
      lines: text,
      approximate,
    });
    const hook = surfaceOf(file(lines));
    hook.rerender({ spec: file(lines) });
    expect(shown).toHaveLength(1);
    // New text, even with the same lines, is a new surface.
    hook.rerender({ spec: file(["one", "two"]) });
    expect(shown).toHaveLength(2);
    const next = ["one", "two"];
    hook.rerender({ spec: file(next) });
    hook.rerender({ spec: file(next, true) });
    expect(shown).toHaveLength(4);
  });
});

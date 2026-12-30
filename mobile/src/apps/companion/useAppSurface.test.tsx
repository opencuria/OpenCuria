import { act, renderHook, waitFor } from "@testing-library/react-native";
import type { ChatInputScope } from "@opencuria/chat-core/chatInputCache";
import { activeRecording, startRecording } from "../../voice/voiceRecording";
import {
  recordingTarget,
  voiceSetupClient,
} from "../../voice/voiceRecording.fixtures";
import { nth, present } from "../../platform/expectations.fixtures";
import type { AppEventRecord, AppTouchEvent } from "./companionNative";
import { useAppSurface } from "./useAppSurface";
import { actAsync } from "../../ui/testing.fixtures";

const RECORDING = "6a1d0f6e-6f8a-4c5e-9a0b-3d2f1e4c5b6a";
const SCOPE: ChatInputScope = {
  workspaceId: "ws-1",
  sessionId: "chat-1",
  harnessId: "native",
};
const APP = {
  app_id: "app-1",
  name: "Todo Demo",
  platform: "android" as const,
};

const mockCapture = {
  sample: jest.fn(() => ({ durationMs: 1200, decibels: -30, recording: true })),
  stop: jest.fn(() =>
    Promise.resolve({
      uri: "file:///cache/rec.m4a",
      durationMs: 4200,
    }),
  ),
  cancel: jest.fn(() => Promise.resolve()),
  onInterrupted: jest.fn(() => () => undefined),
};
jest.mock("../../voice/voiceRecorder", () => ({
  VOICE_MIME_TYPE: "audio/mp4",
  requestMicrophone: jest.fn(() => Promise.resolve("granted")),
  startVoiceCapture: jest.fn(() => Promise.resolve(mockCapture)),
}));
jest.mock("../../platform/haptics", () => ({ lightTapHaptic: jest.fn() }));
jest.mock("expo-crypto", () => ({ randomUUID: () => mockIds.next() }));
const mockIds = {
  values: [] as string[],
  next(): string {
    return this.values.shift() ?? "00000000-0000-4000-8000-000000000000";
  },
};
const mockDeleted: string[] = [];
jest.mock("expo-file-system", () => ({
  File: class {
    mockUri: string;
    constructor(mockUri: string) {
      this.mockUri = mockUri;
    }
    delete() {
      mockDeleted.push(this.mockUri);
    }
  },
}));

const mockNative = {
  touch: null as ((event: AppTouchEvent) => void) | null,
  event: null as ((event: AppEventRecord) => void) | null,
  cover: null as (() => void) | null,
  frames: 0,
  screen: "list",
  covers: [] as string[],
  start: jest.fn(() =>
    Promise.resolve({
      width: 1080,
      height: 2400,
      platform: "android",
    }),
  ),
  stop: jest.fn(() => Promise.resolve()),
  recent: jest.fn(() => Promise.resolve([] as AppEventRecord[])),
};
jest.mock("./companionNative", () => ({
  startAppObservation: () => mockNative.start(),
  stopAppObservation: () => mockNative.stop(),
  recentAppEvents: () => mockNative.recent(),
  captureAppFrame: jest.fn(
    (_id: string, index: number, previous: string | null) => {
      if (previous === mockNative.screen)
        return Promise.resolve({ unchanged: true, capturedAt: Date.now() });
      mockNative.frames += 1;
      return Promise.resolve({
        uri: `file:///cache/opencuria-app-recordings/${String(index)}.jpg`,
        width: 540,
        height: 1200,
        frameId: mockNative.screen,
        capturedAt: Date.now(),
        texts: ["Todos", "Add"],
        coveredBy: mockNative.covers,
      });
    },
  ),
  onAppTouch: (listener: (event: AppTouchEvent) => void) => {
    mockNative.touch = listener;
    return { remove: () => (mockNative.touch = null) };
  },
  onAppEvent: (listener: (event: AppEventRecord) => void) => {
    mockNative.event = listener;
    return { remove: () => (mockNative.event = null) };
  },
  onAppCoverChange: (listener: () => void) => {
    mockNative.cover = listener;
    return { remove: () => (mockNative.cover = null) };
  },
}));

async function record(
  files = recordingTarget(),
  connection = voiceSetupClient(),
) {
  const notify = jest.fn();
  const recording = await act(() =>
    startRecording({
      owner: Symbol("test"),
      scope: SCOPE,
      shared: files,
      client: connection,
      notify,
    }),
  );
  return { recording, files, notify };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockNative.frames = 0;
  mockNative.screen = "list";
  mockNative.covers = [];
  mockDeleted.length = 0;
  mockIds.values = [RECORDING, "clip-1"];
  activeRecording()?.cancel();
});

describe("useAppSurface", () => {
  it("keeps the app's screen, taps and logs on the recording's timeline while the app shows", async () => {
    mockNative.recent.mockResolvedValueOnce([
      {
        t: Date.now() - 3_000,
        kind: "log",
        level: "warn",
        message: "Slow start",
      },
    ]);
    const { recording, files } = await record();
    expect(recording?.id).toBe(RECORDING);
    const view = renderHook(
      ({ shown }: { shown: boolean }) => {
        useAppSurface(shown, APP);
      },
      {
        initialProps: { shown: true },
      },
    );
    await waitFor(() => {
      expect(mockNative.frames).toBe(1);
    });
    await actAsync(() => {
      mockNative.touch?.({
        t: Date.now(),
        phase: "down",
        x: 540,
        y: 1200,
        mode: "point",
        element: {
          role: "button",
          text: "Add",
          test_id: "add-button",
          interactive: true,
          bounds: [0, 1080, 1080, 240],
        },
      });
      mockNative.event?.({
        t: Date.now(),
        kind: "network",
        method: "GET",
        url: "http://api.opencuria.local:8080/todos?key=1",
        status: 500,
        durationMs: 120,
      });
    });
    await actAsync(() => {
      mockNative.touch?.({
        t: Date.now(),
        phase: "up",
        x: 540,
        y: 1200,
        mode: "point",
      });
    });
    // The sheet covers the app: its touches are not the recording's.
    view.rerender({ shown: false });
    await actAsync(() => {
      mockNative.touch?.({
        t: Date.now(),
        phase: "down",
        x: 1,
        y: 1,
        mode: "point",
      });
    });
    // Back on the app, its screen is captured again; it changed meanwhile.
    mockNative.screen = "details";
    view.rerender({ shown: true });
    await waitFor(() => {
      expect(mockNative.frames).toBe(2);
    });
    await act(async () => {
      await present(recording).finish();
    });

    expect(files.queue.add).toHaveBeenCalledWith(
      expect.objectContaining({
        id: "clip-1",
        target: SCOPE,
        durationMs: 4200,
        visual: { kind: "app", recordingId: RECORDING },
      }),
    );
    const [id, json, frames] = nth(files.files.adoptVisual.mock.calls, 0);
    expect(id).toBe("clip-1");
    expect(frames).toEqual([
      "file:///cache/opencuria-app-recordings/0.jpg",
      "file:///cache/opencuria-app-recordings/1.jpg",
    ]);
    const timeline: unknown = JSON.parse(json);
    const earlierLog: unknown = expect.stringMatching(
      /^\(3\.\d s before recording\) Slow start$/,
    );
    expect(timeline).toMatchObject({
      // One press: the sheet covered the app at the second one.
      pointers: [
        {
          event: "down",
          x: 270,
          y: 600,
          mode: "point",
          target: {
            kind: "app",
            path: `/workspace/.opencuria/recordings/${RECORDING}/frames/000000.jpg`,
            width: 540,
            height: 1200,
          },
          element: {
            role: "button",
            test_id: "add-button",
            bounds: [0, 540, 540, 120],
          },
        },
        { event: "up" },
      ],
      frames: [{ texts: ["Todos", "Add"] }, expect.anything()],
      events: [
        {
          kind: "log",
          message: earlierLog,
        },
        {
          kind: "network",
          url: "http://api.opencuria.local:8080/todos?key=…",
          status: 500,
        },
      ],
      app: APP,
    });
    // One observation for the whole recording, stopped as it ends.
    expect(mockNative.start).toHaveBeenCalledTimes(1);
    expect(mockNative.stop).toHaveBeenCalled();
    expect(activeRecording()).toBeNull();
  });

  it("captures the app at once when a system screen covers it, without a touch", async () => {
    const { recording, files } = await record();
    renderHook(() => {
      useAppSurface(true, APP);
    });
    await waitFor(() => {
      expect(mockNative.frames).toBe(1);
    });
    mockNative.screen = "list behind a photo picker";
    mockNative.covers = ["system"];
    await actAsync(() => {
      mockNative.cover?.();
    });
    expect(mockNative.frames).toBe(2);
    await act(async () => {
      await present(recording).finish();
    });
    expect(mockNative.cover).toBeNull();
    const [, json] = nth(files.files.adoptVisual.mock.calls, 0);
    const { frames } = JSON.parse(json) as { frames: unknown[] };
    expect(frames[0]).not.toHaveProperty("covered_by");
    expect(frames[1]).toMatchObject({ covered_by: ["system"] });
  });

  it("deletes the frames of a discarded recording", async () => {
    const { recording, files } = await record();
    renderHook(() => {
      useAppSurface(true, APP);
    });
    await waitFor(() => {
      expect(mockNative.frames).toBe(1);
    });
    await actAsync(() => {
      present(recording).cancel();
    });
    expect(mockCapture.cancel).toHaveBeenCalled();
    await waitFor(() => {
      expect(mockNative.stop).toHaveBeenCalled();
    });
    expect(mockDeleted).toEqual([
      "file:///cache/opencuria-app-recordings/0.jpg",
    ]);
    expect(files.queue.add).not.toHaveBeenCalled();
  });

  it("observes nothing while no recording runs", () => {
    renderHook(() => {
      useAppSurface(true, APP);
    });
    expect(mockNative.start).not.toHaveBeenCalled();
  });
});

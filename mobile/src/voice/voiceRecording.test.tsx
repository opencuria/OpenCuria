import { act, renderHook } from "@testing-library/react-native";
import type { ChatInputScope } from "@opencuria/chat-core/chatInputCache";
import type {
  VisualSurface,
  VisualSurfaceSpec,
} from "@opencuria/chat-core/visualRecorder";
import { buildVoiceSettings } from "@opencuria/client/types/voice.fixtures";
import { useRecordingSurface } from "./useRecordingSurface";
import {
  activeRecording,
  cancelRecording,
  finishRecording,
  setRecordingMode,
  startRecording,
  useActiveRecording,
  usePointMode,
  type StartRecordingOptions,
} from "./voiceRecording";
import { nth, present } from "../platform/expectations.fixtures";
import { actAsync } from "../ui/testing.fixtures";

type Target = StartRecordingOptions["shared"];
type Files = Target["files"];

const RECORDING = "6a1d0f6e-6f8a-4c5e-9a0b-3d2f1e4c5b6a";
const SCOPE: ChatInputScope = {
  workspaceId: "ws-1",
  sessionId: "chat-1",
  harnessId: "native",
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
jest.mock("./voiceRecorder", () => ({
  VOICE_MIME_TYPE: "audio/mp4",
  requestMicrophone: jest.fn(() => Promise.resolve("granted")),
  startVoiceCapture: jest.fn(() => Promise.resolve(mockCapture)),
}));
jest.mock("../platform/haptics", () => ({ lightTapHaptic: jest.fn() }));
const mockIds: string[] = [];
jest.mock("expo-crypto", () => ({
  randomUUID: () => mockIds.shift() ?? "00000000-0000-4000-8000-000000000000",
}));
jest.mock("expo-file-system", () => ({
  File: class {
    delete = () => undefined;
  },
}));

function shared() {
  return {
    files: {
      adopt: jest.fn<ReturnType<Files["adopt"]>, Parameters<Files["adopt"]>>(
        () => Promise.resolve(3000),
      ),
      adoptVisual: jest.fn<
        ReturnType<Files["adoptVisual"]>,
        Parameters<Files["adoptVisual"]>
      >(() => Promise.resolve()),
      remove: jest.fn<ReturnType<Files["remove"]>, Parameters<Files["remove"]>>(
        () => Promise.resolve(),
      ),
    },
    queue: {
      add: jest.fn<
        ReturnType<Target["queue"]["add"]>,
        Parameters<Target["queue"]["add"]>
      >(() => Promise.resolve()),
    },
  };
}

function client(available = true) {
  return {
    voice: {
      config: jest.fn(() =>
        Promise.resolve(
          buildVoiceSettings({
            available,
            reason: available ? "" : "Connect a speech provider",
            max_audio_bytes: 8_000_000,
          }),
        ),
      ),
    },
  };
}

async function record(files = shared(), connection = client()) {
  const notify = jest.fn();
  let started = false;
  await act(async () => {
    started = Boolean(
      await startRecording({
        owner: Symbol("test"),
        scope: SCOPE,
        shared: files,
        client: connection,
        notify,
      }),
    );
  });
  return { started, files, notify };
}

/** The surface a viewer hook returns; the test fails while there is none. */
function surface(view: { result: { current: VisualSurface | null } }) {
  return present(view.result.current, "a recording surface");
}

const LINES = ["const total = 1;", "export default total;"];
const IMAGE: VisualSurfaceSpec = {
  kind: "image",
  path: "/workspace/screens/login.png",
  width: 1600,
  height: 800,
};
const FILE: VisualSurfaceSpec = {
  kind: "file",
  path: "/workspace/src/total.ts",
  lines: LINES,
};

beforeEach(() => {
  jest.clearAllMocks();
  mockIds.splice(0, mockIds.length, RECORDING, "clip-1");
  activeRecording()?.cancel();
});

describe("voice recordings", () => {
  it("keeps the pictures and file lines shown meanwhile, without a single screenshot", async () => {
    const { started, files } = await record();
    expect(started).toBe(true);
    const state = renderHook(() => ({
      recording: useActiveRecording(),
      pointing: usePointMode(),
    }));
    const viewer = renderHook(
      ({ spec }: { spec: VisualSurfaceSpec | null }) =>
        useRecordingSurface(spec),
      { initialProps: { spec: FILE } },
    );
    expect(state.result.current.recording).toMatchObject({
      id: RECORDING,
      phase: "recording",
      mode: "use",
      surface: { kind: "file", pointable: true },
    });
    act(() => {
      surface(viewer).view([0, 1, 100, 1]);
      surface(viewer).pointer({
        event: "down",
        point: { x: 2, y: 1 },
        mode: "use",
      });
      surface(viewer).pointer({
        event: "up",
        point: { x: 2, y: 1 },
        mode: "use",
      });
    });
    // A picture opens above the file and takes over.
    const picture = renderHook(() => useRecordingSurface(IMAGE));
    expect(state.result.current.recording?.surface?.kind).toBe("image");
    // Like the viewer: the whole picture shows.
    act(() => {
      surface(picture).view();
    });
    act(() => {
      setRecordingMode("point");
    });
    expect(state.result.current.pointing).toBe(true);
    act(() => {
      surface(picture).pointer({
        event: "down",
        point: { x: 400, y: 300 },
        mode: "point",
      });
      surface(picture).pointer({
        event: "up",
        point: { x: 420, y: 310 },
        mode: "point",
      });
    });
    picture.unmount();
    expect(state.result.current.recording?.surface?.kind).toBe("file");
    await actAsync(() => {
      finishRecording();
    });

    const [id, json, frames] = nth(files.files.adoptVisual.mock.calls, 0);
    expect(id).toBe("clip-1");
    expect(frames).toEqual([]);
    const timeline: unknown = JSON.parse(json);
    expect(timeline).toMatchObject({
      frames: [],
      views: [
        { target: { kind: "file" }, region: [0, 1, 21, 1] },
        { target: { kind: "image" } },
        { target: { kind: "file" } },
      ],
      pointers: [
        {
          event: "down",
          x: 2,
          y: 1,
          target: {
            kind: "file",
            path: "/workspace/src/total.ts",
            width: 21,
            height: 2,
          },
          element: { role: "line", text: "export default total;" },
        },
        expect.anything(),
        { event: "down", x: 400, y: 300, mode: "point", target: IMAGE },
        expect.anything(),
      ],
    });
    expect(timeline).not.toHaveProperty("app");
    expect(files.queue.add).toHaveBeenCalledWith(
      expect.objectContaining({
        id: "clip-1",
        target: SCOPE,
        send: false,
        visual: { kind: "pointing", recordingId: RECORDING },
      }),
    );
    expect(state.result.current.recording).toBeNull();
  });

  it("runs one recording at a time and discards it on request", async () => {
    const first = await record();
    const second = await record();
    expect(first.started).toBe(true);
    expect(second.started).toBe(false);
    act(() => {
      cancelRecording();
    });
    expect(mockCapture.cancel).toHaveBeenCalled();
    expect(activeRecording()).toBeNull();
    expect(first.files.queue.add).not.toHaveBeenCalled();
  });

  it("stops at once and says why when voice input is not set up", async () => {
    const { notify } = await record(shared(), client(false));
    await actAsync(() => undefined);
    expect(activeRecording()).toBeNull();
    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({
        tone: "error",
        message: "Voice input isn’t set up. Connect a speech provider.",
      }),
    );
  });

  it("keeps a recording stopped at the limit within it", async () => {
    // The recorder reports a few milliseconds past ten minutes.
    mockCapture.stop.mockResolvedValueOnce({
      uri: "file:///cache/rec.m4a",
      durationMs: 600_087.4,
    });
    const { files } = await record();
    await actAsync(() => {
      finishRecording();
    });
    expect(files.queue.add).toHaveBeenCalledWith(
      expect.objectContaining({ durationMs: 600_000 }),
    );
  });

  it("rejects a recording too short to hold speech", async () => {
    mockCapture.stop.mockResolvedValueOnce({
      uri: "file:///cache/rec.m4a",
      durationMs: 150,
    });
    const { files, notify } = await record();
    await actAsync(() => {
      finishRecording();
    });
    expect(files.files.remove).toHaveBeenCalledWith({ id: "clip-1" });
    expect(files.queue.add).not.toHaveBeenCalled();
    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({ tone: "error" }),
    );
  });
});

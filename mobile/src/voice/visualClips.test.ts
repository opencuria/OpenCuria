import { beforeEach, describe, expect, it, vi } from "vitest";
import { File } from "expo-file-system";
import {
  __directories,
  __files,
  __setUpload,
  __uploads,
} from "../platform/test-mocks/expo-file-system";
import { recordingFramePath } from "@opencuria/chat-core/visualRecording";
import { voiceFailure } from "@opencuria/chat-core/voiceInput";
import { uploadServer } from "../platform/fileUpload.fixtures";
import { createLocalFiles } from "../platform/localFiles";
import { nth } from "../platform/expectations.fixtures";
import { attachVisualClip, type VisualClipClient } from "./visualClips";
import { VoiceClipFiles, type ChatVoiceClip } from "./voiceClipStore";

const RECORDING = "6a1d0f6e-6f8a-4c5e-9a0b-3d2f1e4c5b6a";
const TRANSCRIPT = {
  text: "Make this green.",
  segments: [{ start_ms: 100, end_ms: 900, text: "Make this green." }],
  timing: "provider" as const,
};

function files() {
  return new VoiceClipFiles(
    "https://curia.test/api/v1|org-a|7",
    createLocalFiles("opencuria-voice", "documents"),
  );
}

function clip(): ChatVoiceClip {
  return {
    id: "clip-1",
    workspaceId: "ws-1",
    target: { workspaceId: "ws-1", sessionId: "chat-1", harnessId: "native" },
    mimeType: "audio/mp4",
    durationMs: 2000,
    bytes: 5,
    createdAt: "2026-11-24T10:00:00.000Z",
    visual: { kind: "app", recordingId: RECORDING },
  };
}

function frame(name: string): string {
  const file = new File(`file:///cache/opencuria-app-recordings/${name}`);
  file.create({ intermediates: true });
  file.write("jpeg");
  return file.uri;
}

function connect() {
  const { client, signed } = uploadServer();
  return {
    signed,
    files: client.files,
    voice: {
      saveRecording: vi.fn<VisualClipClient["voice"]["saveRecording"]>(() =>
        Promise.resolve({
          path: `/workspace/.opencuria/recordings/${RECORDING}/timeline.md`,
        }),
      ),
    },
  };
}

beforeEach(() => {
  __files.clear();
  __directories.clear();
  __uploads.length = 0;
  __setUpload((_url, file) => ({
    status: 201,
    body: JSON.stringify({ path: `/saved/${file.name}`, size: 4 }),
    headers: {},
  }));
});

describe("attachVisualClip", () => {
  it("uploads the frames, saves the timeline and returns its path", async () => {
    const store = files();
    const first = recordingFramePath(RECORDING, 0);
    await store.adoptVisual(
      "clip-1",
      JSON.stringify({
        pointers: [
          {
            t_ms: 500,
            event: "down",
            x: 10,
            y: 20,
            mode: "point",
            target: { kind: "app", path: first, width: 540, height: 1200 },
          },
        ],
        frames: [{ t_ms: 0, path: first, texts: ["Todos"] }],
        events: [{ t_ms: 600, kind: "log", level: "info", message: "Added" }],
        app: { app_id: "app-1", name: "Todo Demo", platform: "android" },
      }),
      [frame("000000.jpg")],
    );
    const connection = connect();
    const result = await attachVisualClip(
      { client: connection, files: store, clip: clip() },
      TRANSCRIPT,
      new AbortController().signal,
    );
    expect(connection.signed).toEqual([
      {
        workspaceId: "ws-1",
        directory: `/workspace/.opencuria/recordings/${RECORDING}/frames`,
        filename: "000000.jpg",
        size: 4,
        conflict: "replace",
      },
    ]);
    expect(__uploads).toHaveLength(1);
    const manifest = nth(connection.voice.saveRecording.mock.calls, 0)[1];
    expect(manifest).toMatchObject({
      recording_id: RECORDING,
      duration_ms: 2000,
      text: "Make this green.",
      frames: [{ t_ms: 0, path: first, texts: ["Todos"] }],
      app: { name: "Todo Demo" },
    });
    expect(manifest.pointers).toHaveLength(1);
    expect(result.recording_path).toBe(
      `/workspace/.opencuria/recordings/${RECORDING}/timeline.md`,
    );
  });

  it("reports a failed upload so that the queue knows whether to retry", async () => {
    vi.useFakeTimers();
    const store = files();
    const first = recordingFramePath(RECORDING, 0);
    await store.adoptVisual(
      "clip-1",
      JSON.stringify({ pointers: [], frames: [{ t_ms: 0, path: first }] }),
      [frame("000000.jpg")],
    );
    const attach = async () => {
      const failure = attachVisualClip(
        { client: connect(), files: store, clip: clip() },
        TRANSCRIPT,
        new AbortController().signal,
      ).catch(voiceFailure);
      await vi.advanceTimersByTimeAsync(61_000);
      return failure;
    };
    const refusal = (status: number, detail: string) => () => ({
      status,
      body: JSON.stringify({ detail }),
      headers: {},
    });
    __setUpload(refusal(503, "Runner offline"));
    await expect(attach()).resolves.toMatchObject({
      kind: "unavailable",
      message: "Runner offline",
    });
    __setUpload(refusal(507, "The disk is full."));
    await expect(attach()).resolves.toMatchObject({
      kind: "rejected",
      message: "The disk is full.",
    });
    __setUpload(() => Promise.reject(new Error("Lost.")));
    await expect(attach()).resolves.toMatchObject({ kind: "offline" });
    vi.useRealTimers();
  });

  it("keeps the text without a timeline once the frames are gone", async () => {
    const connection = connect();
    const result = await attachVisualClip(
      { client: connection, files: files(), clip: clip() },
      TRANSCRIPT,
      new AbortController().signal,
    );
    expect(result).toEqual(TRANSCRIPT);
    expect(connection.voice.saveRecording).not.toHaveBeenCalled();
  });
});

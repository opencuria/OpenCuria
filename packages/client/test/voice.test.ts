import { afterEach, describe, expect, it, vi } from "vitest";
import { VOICE_TRANSCRIBE_TIMEOUT_MS } from "@opencuria/chat-core/voiceInput";
import { createVoiceApi } from "../src/voice";
import { buildVoiceTranscript } from "../src/types/voice.fixtures";
import {
  clientOptions,
  hangingFetch,
  jsonResponse,
  recordingFetch,
} from "./testUtils";

const TRANSCRIPTION = {
  audio_base64: "UklGRg==",
  duration_ms: 1200,
  mime_type: "audio/webm",
};

const RECORDING = {
  recording_id: "rec-1",
  duration_ms: 1200,
  frames: [],
  pointers: [],
  segments: [],
  text: "click here",
  timing: "provider" as const,
};

afterEach(() => {
  vi.useRealTimers();
});

describe("voice API", () => {
  it("reads the config, transcribes and saves recordings of a workspace", async () => {
    const transcript = buildVoiceTranscript({ text: "hello" });
    const { fetch, calls } = recordingFetch(() => jsonResponse(transcript));
    const { api } = clientOptions().create(fetch);
    const voice = createVoiceApi(() => api);
    await voice.config("ws 1");
    await expect(voice.transcribe("ws 1", TRANSCRIPTION)).resolves.toEqual(
      transcript,
    );
    await voice.saveRecording("ws 1", RECORDING);
    const base = "https://api.example/api/v1/workspaces/ws%201/voice";
    expect(calls.map(({ url, method, body }) => [url, method, body])).toEqual([
      [`${base}/config/`, "GET", undefined],
      [`${base}/transcribe/`, "POST", TRANSCRIPTION],
      [`${base}/recordings/`, "POST", RECORDING],
    ]);
    expect(calls.map((call) => call.organization)).toEqual([
      "org-a",
      "org-a",
      "org-a",
    ]);
  });

  it("lets a transcription run past the default request timeout", async () => {
    vi.useFakeTimers();
    const { api } = clientOptions().create(hangingFetch());
    const voice = createVoiceApi(() => api);
    const config = voice.config("ws").catch((error: unknown) => error);
    const transcription = voice
      .transcribe("ws", TRANSCRIPTION)
      .catch((error: unknown) => error);
    let settled = false;
    void transcription.then(() => {
      settled = true;
    });
    await vi.advanceTimersByTimeAsync(30_000);
    await expect(config).resolves.toMatchObject({ code: "timeout" });
    // The transcription's own deadline: the model's limit plus ten seconds.
    await vi.advanceTimersByTimeAsync(VOICE_TRANSCRIBE_TIMEOUT_MS - 21_000);
    expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1_000);
    await expect(transcription).resolves.toMatchObject({ code: "timeout" });
  });

  it("rejects with the server's error", async () => {
    const { api } = clientOptions().create(() =>
      Promise.resolve(
        jsonResponse({ detail: "Voice is off", code: "voice_disabled" }, 409),
      ),
    );
    await expect(createVoiceApi(() => api).config("ws")).rejects.toMatchObject({
      status: 409,
      code: "voice_disabled",
      message: "Voice is off",
    });
  });
});

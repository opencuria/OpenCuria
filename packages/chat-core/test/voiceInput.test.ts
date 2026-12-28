import { describe, expect, it } from "vitest";
import {
  VOICE_MAX_AUDIO_BYTES,
  VOICE_MAX_DURATION_MS,
  VOICE_OFFLINE_MESSAGE,
  appendDictation,
  voiceFailure,
  voiceRecordingLimits,
  voiceRecordingProblem,
} from "../src/voiceInput";

/** What a timed-out transcription tells the user (voiceInput.ts). */
const VOICE_TIMEOUT_MESSAGE =
  "Voice input processing timed out. Retry or discard the recording.";

describe("voice input rules", () => {
  it("lets the server lower but never raise the recording limits", () => {
    expect(voiceRecordingLimits()).toEqual({
      maxDurationMs: VOICE_MAX_DURATION_MS,
      maxAudioBytes: VOICE_MAX_AUDIO_BYTES,
    });
    expect(
      voiceRecordingLimits({ max_duration_ms: 60_000, max_audio_bytes: 99e9 }),
    ).toEqual({ maxDurationMs: 60_000, maxAudioBytes: VOICE_MAX_AUDIO_BYTES });
  });

  it("rejects recordings that cannot hold speech before sending audio", () => {
    const ok = { durationMs: 1000, bytes: 1000, hasSignal: true };
    expect(voiceRecordingProblem(ok)).toBeNull();
    expect(voiceRecordingProblem({ ...ok, hasSignal: null })).toBeNull();
    expect(voiceRecordingProblem({ ...ok, durationMs: 150 })).toMatch(
      /too short/,
    );
    expect(voiceRecordingProblem({ ...ok, bytes: 0 })).toMatch(/too short/);
    expect(voiceRecordingProblem({ ...ok, hasSignal: false })).toMatch(
      /No microphone audio/,
    );
    expect(
      voiceRecordingProblem({ ...ok, bytes: 11, maxAudioBytes: 10 }),
    ).toMatch(/size limit/);
  });

  it("tells a lost connection from a busy service and a refused recording", () => {
    // A request or a file transfer without an answer.
    expect(
      voiceFailure({ code: "network", message: "The upload failed." }),
    ).toEqual({ kind: "offline", message: VOICE_OFFLINE_MESSAGE });
    // A mistake of the app is not taken for a lost connection.
    expect(voiceFailure(new TypeError("clip is undefined"))).toEqual({
      kind: "rejected",
      message: "clip is undefined",
    });
    expect(voiceFailure({ status: 0, code: "timeout" })).toMatchObject({
      kind: "timeout",
      message: VOICE_TIMEOUT_MESSAGE,
    });
    expect(
      voiceFailure({ status: 504, message: "Speech transcription timed out" }),
    ).toEqual({
      kind: "unavailable",
      message: "Speech transcription timed out",
    });
    expect(voiceFailure({ status: 429 })).toMatchObject({
      kind: "unavailable",
    });
    expect(
      voiceFailure({
        status: 409,
        code: "voice_provider_missing",
        message: "Select a connected speech provider",
      }),
    ).toEqual({
      kind: "rejected",
      code: "voice_provider_missing",
      message: "Select a connected speech provider",
    });
    expect(voiceFailure(new Error("Provider unavailable"))).toEqual({
      kind: "rejected",
      message: "Provider unavailable",
    });
  });

  it("appends dictation on its own line after the draft", () => {
    expect(appendDictation("", "  Hello.  ")).toBe("Hello.");
    expect(appendDictation("Fix this:  \n", "Hello.")).toBe(
      "Fix this:\nHello.",
    );
    expect(appendDictation("Draft", "")).toBe("Draft");
    expect(appendDictation("", "Look.", "/workspace/rec/timeline.md")).toBe(
      "Look.\n\nPointing recording (timeline of the transcript with timestamps, pointer, shown images and file lines, desktop frames): @file:/workspace/rec/timeline.md",
    );
    expect(
      appendDictation("Draft", " This. ", "/workspace/rec/timeline.md", "app"),
    ).toBe(
      "Draft\nThis.\n\nApp recording (timeline of the transcript with timestamps, taps, screens and app logs): @file:/workspace/rec/timeline.md",
    );
  });
});

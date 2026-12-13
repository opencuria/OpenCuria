/** Complete voice REST values for tests; each test overrides what it checks. */
import type { VoiceSettings, VoiceTranscript } from "./voice";

/** @internal Test fixture. */
export function buildVoiceSettings(
  overrides: Partial<VoiceSettings> = {},
): VoiceSettings {
  return {
    available: true,
    reason: "",
    default_model: "",
    cleanup_model: "",
    models: [],
    max_audio_bytes: 8388608,
    max_duration_ms: 600000,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildVoiceTranscript(
  overrides: Partial<VoiceTranscript> = {},
): VoiceTranscript {
  return {
    text: "",
    raw_text: "",
    segments: [],
    segments_kind: "source",
    timing: "provider",
    speech_model: "",
    cleanup_model: "",
    cleanup_warning: "",
    ...overrides,
  };
}

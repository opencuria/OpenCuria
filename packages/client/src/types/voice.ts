/** Voice transcription and recordings. */

/** Voice capabilities of the organization, also per workspace. */
export interface VoiceSettings {
  available: boolean;
  reason?: string;
  models: Array<{ id: string; name: string }>;
  default_model: string;
  cleanup_model: string;
  max_duration_ms: number;
  max_audio_bytes: number;
}

/** A phrase and its interval relative to the recording's start. */
export interface VoiceSegment {
  start_ms: number;
  end_ms: number;
  text: string;
  raw_text?: string;
}

/** Edited dictation with the speech model's timed source phrases. */
export interface VoiceTranscript {
  text: string;
  raw_text?: string;
  segments: VoiceSegment[];
  timing: "provider" | "approximate";
  segments_kind?: "source";
  cleanup_warning?: string;
  speech_model?: string;
  cleanup_model?: string;
}

/** One complete, independently decodable recording. */
export interface VoiceTranscribeInput {
  audio_base64: string;
  /** E.g. `audio/webm` from browsers, `audio/mp4` from the app. */
  mime_type: string;
  duration_ms: number;
}

/**
 * Original image pixels, a recorded desktop or app frame, or a text file
 * (`width` columns, `height` lines) a pointer refers to.
 */
export interface VoicePointerTarget {
  kind: "image" | "desktop" | "app" | "file";
  path: string;
  width: number;
  height: number;
}

/** The app control or file line under a finger (`@opencuria/chat-core/visualRecording`). */
export interface VoicePointerElement {
  role?: string;
  label?: string;
  text?: string;
  test_id?: string;
  type?: string;
  interactive?: boolean;
  bounds?: [number, number, number, number];
}

export interface VoicePointer {
  t_ms: number;
  event: "move" | "down" | "up" | "leave";
  x: number | null;
  y: number | null;
  target: VoicePointerTarget | null;
  /** Touches (mobile): a finger that used the surface or only pointed. */
  mode?: "use" | "point";
  element?: VoicePointerElement;
}

/** What part of an image or file was on screen from `t_ms` on. */
export interface VoiceView {
  t_ms: number;
  /** Null once the user went back from it. */
  target: VoicePointerTarget | null;
  /** `[x, y, width, height]` in target units; the whole target when absent. */
  region?: [number, number, number, number];
  /** Estimated from a rendered preview (Markdown, tables). */
  approximate?: boolean;
}

/** A log line, error or backend request of an app recording. */
export interface VoiceAppEvent {
  t_ms: number;
  kind: "log" | "error" | "network";
  level?: "debug" | "info" | "warn" | "error";
  message?: string;
  method?: string;
  url?: string;
  status?: number;
  duration_ms?: number;
}

/** Manifest of a pointing or app recording; frames were uploaded beforehand. */
export interface VoiceRecordingInput extends VoiceTranscript {
  recording_id: string;
  duration_ms: number;
  pointers: VoicePointer[];
  frames: Array<{ t_ms: number; path: string; texts?: string[] }>;
  views?: VoiceView[];
  events?: VoiceAppEvent[];
  app?: {
    app_id: string;
    name: string;
    version?: string;
    platform: "android" | "ios";
  };
}

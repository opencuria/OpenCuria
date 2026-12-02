/**
 * The dictation interface between the voice services, which record and
 * transcribe, and the composer, which shows them.
 */
import type { DictationRecordingKind } from "@opencuria/chat-core/voiceInput";
import type { VoiceClipStatus } from "@opencuria/chat-core/voiceTranscriptions";

/** Time and levels of a running recording, read by what shows them. */
export interface ComposerVoiceMeter {
  subscribe: (listener: () => void) => () => void;
  getSnapshot: () => { elapsedMs: number; levels: readonly number[] };
}

/** The recording on screen. */
export interface ComposerVoiceRecording {
  /** `starting` waits for the microphone, `finishing` saves the file. */
  phase: "starting" | "recording" | "finishing";
  elapsedMs: number;
  /** Recent microphone levels (0..1), oldest first. */
  levels: readonly number[];
  /** When present, time and levels come from here instead. */
  meter?: ComposerVoiceMeter;
}

/** A recording of this chat that waits for its text. */
export interface ComposerVoiceClip {
  id: string;
  durationMs: number;
  status: VoiceClipStatus;
}

export interface ComposerVoiceNotice {
  message: string;
  tone: "error" | "neutral";
  action?: { label: string; onPress: () => void };
}

/** Takes a transcript of the chat on screen; `send` asks to send it at once. */
/** A recording saved beside the transcript, referenced in the draft. */
export interface ComposerVoiceRecordingRef {
  path: string;
  kind: DictationRecordingKind;
}

export type ComposerVoiceReceiver = (
  text: string,
  send: boolean,
  recording?: ComposerVoiceRecordingRef,
) => void;

/** Dictation in the composer; the host owns recording and transcription. */
export interface ComposerVoice {
  recording: ComposerVoiceRecording | null;
  clips: readonly ComposerVoiceClip[];
  notice: ComposerVoiceNotice | null;
  start: () => void;
  /** Stop recording; the text goes to the draft or, with `send`, is sent. */
  finish: (send: boolean) => void;
  /** Discard the recording on screen. */
  cancel: () => void;
  retry: (id: string) => void;
  discard: (id: string) => void;
  dismissNotice: () => void;
  /** The composer on screen registers itself; returns the unregistration. */
  receive: (receiver: ComposerVoiceReceiver) => () => void;
}

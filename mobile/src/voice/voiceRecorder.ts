import { Platform } from "react-native";
import { File } from "expo-file-system";
import { VOICE_BITS_PER_SECOND } from "@opencuria/chat-core/voiceInput";

type AudioModule = typeof import("expo-audio");
type KeepAwakeModule = typeof import("expo-keep-awake");
type Recorder = InstanceType<AudioModule["AudioModule"]["AudioRecorder"]>;
type RecorderStatus = ReturnType<Recorder["getStatus"]>;

/** AAC in an MPEG-4 container; the server reads it as `audio/mp4`. */
export const VOICE_MIME_TYPE = "audio/mp4";
const KEEP_AWAKE_TAG = "opencuria-dictation";

let audio: Promise<AudioModule | null> | undefined;
let keepAwake: Promise<KeepAwakeModule | null> | undefined;

/**
 * Loaded on first use, as their native modules load on import: a development
 * client without them reports dictation as unavailable instead of crashing.
 */
function audioModule(): Promise<AudioModule | null> {
  audio ??= import("expo-audio").catch(() => null);
  return audio;
}

function keepAwakeModule(): Promise<KeepAwakeModule | null> {
  keepAwake ??= import("expo-keep-awake").catch(() => null);
  return keepAwake;
}

export type MicrophoneAccess = "granted" | "denied" | "blocked" | "unavailable";

/** Ask for the microphone; `blocked` means only Settings can allow it now. */
export async function requestMicrophone(): Promise<MicrophoneAccess> {
  const module = await audioModule();
  if (!module) return "unavailable";
  const current = await module.getRecordingPermissionsAsync();
  if (current.granted) return "granted";
  if (!current.canAskAgain) return "blocked";
  const requested = await module.requestRecordingPermissionsAsync();
  if (requested.granted) return "granted";
  return requested.canAskAgain ? "denied" : "blocked";
}

/** One reading of a running capture. */
interface VoiceSample {
  durationMs: number;
  /** dBFS, or null when the platform did not measure. */
  decibels: number | null;
  /** False once the system paused the recording, e.g. for a call. */
  recording: boolean;
}

/** A running microphone recording into a file. */
export interface VoiceCapture {
  sample(): VoiceSample;
  /** Finish the file; resolves with where it is and how long it runs. */
  stop(): Promise<{ uri: string; durationMs: number }>;
  /** Stop and delete the file. */
  cancel(): Promise<void>;
  /** The system ended the recording (encoder error, media services reset). */
  onInterrupted(listener: () => void): () => void;
}

/** Mono speech at the bit rate the web client uses; ten minutes stay small. */
function recorderOptions(module: AudioModule): Record<string, unknown> {
  const common = {
    extension: ".m4a",
    sampleRate: 44_100,
    numberOfChannels: 1,
    bitRate: VOICE_BITS_PER_SECOND,
    isMeteringEnabled: true,
  };
  return Platform.OS === "ios"
    ? {
        ...common,
        outputFormat: module.IOSOutputFormat.MPEG4AAC,
        audioQuality: module.AudioQuality.HIGH,
      }
    : { ...common, outputFormat: "mpeg4", audioEncoder: "aac" };
}

async function releaseSession(module: AudioModule): Promise<void> {
  void (await keepAwakeModule())
    ?.deactivateKeepAwake(KEEP_AWAKE_TAG)
    .catch(() => undefined);
  // Playback (videos, published apps) gets the session back.
  await module
    .setAudioModeAsync({
      allowsRecording: false,
      interruptionMode: "mixWithOthers",
    })
    .catch(() => undefined);
}

/** The measured level in dBFS, or null when the platform did not measure. */
function decibels(status: RecorderStatus): number | null {
  return typeof status.metering === "number" && Number.isFinite(status.metering)
    ? status.metering
    : null;
}

/** A recorder that records into a file; it gives the session back once. */
class RecorderCapture implements VoiceCapture {
  private readonly started = Date.now();
  private lastDuration = 0;
  private finished = false;
  private readonly listeners = new Set<() => void>();
  private readonly subscription: { remove(): void };

  constructor(
    private readonly module: AudioModule,
    private readonly recorder: Recorder,
  ) {
    this.subscription = recorder.addListener(
      "recordingStatusUpdate",
      (status) => {
        if (!this.finished && (status.hasError || status.mediaServicesDidReset))
          for (const listener of [...this.listeners]) listener();
      },
    );
  }

  sample(): VoiceSample {
    const status = this.recorder.getStatus();
    if (status.durationMillis > 0) this.lastDuration = status.durationMillis;
    return {
      durationMs: this.lastDuration,
      decibels: decibels(status),
      recording: status.isRecording,
    };
  }

  async stop(): Promise<{ uri: string; durationMs: number }> {
    const status = this.recorder.getStatus();
    if (status.durationMillis > 0) this.lastDuration = status.durationMillis;
    const uri = await this.finish();
    // Paused time (a call) is not part of the recording.
    return { uri, durationMs: this.lastDuration || Date.now() - this.started };
  }

  async cancel(): Promise<void> {
    const uri = await this.finish().catch(() => null);
    if (!uri) return;
    try {
      const file = new File(uri);
      if (file.exists) file.delete();
    } catch {
      // The cache is cleared by the system eventually.
    }
  }

  onInterrupted(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private async finish(): Promise<string> {
    this.finished = true;
    this.subscription.remove();
    const recorder = this.recorder;
    try {
      if (recorder.isRecording || recorder.getStatus().canRecord)
        await recorder.stop();
    } finally {
      await releaseSession(this.module);
    }
    const uri = recorder.uri ?? recorder.getStatus().url;
    recorder.release();
    if (!uri) throw new Error("The recording has no file.");
    return uri;
  }
}

/**
 * Start recording into the app's cache. Other audio pauses while the user
 * speaks and the screen stays on, so a long dictation is not cut by the lock.
 * `mixWithOthers` keeps an open app's own sounds playing (app recordings).
 */
export async function startVoiceCapture(
  options: { mixWithOthers?: boolean | undefined } = {},
): Promise<VoiceCapture> {
  const module = await audioModule();
  if (!module) throw new Error("Dictation needs an updated app.");
  await module.setAudioModeAsync({
    allowsRecording: true,
    playsInSilentMode: true,
    interruptionMode: options.mixWithOthers ? "mixWithOthers" : "doNotMix",
  });
  let recorder: Recorder | null = null;
  try {
    recorder = new module.AudioModule.AudioRecorder(recorderOptions(module));
    await recorder.prepareToRecordAsync();
    recorder.record();
  } catch (error) {
    recorder?.release();
    await releaseSession(module);
    throw error;
  }
  void keepAwakeModule()
    .then((keep) => keep?.activateKeepAwakeAsync(KEEP_AWAKE_TAG))
    .catch(() => undefined);
  return new RecorderCapture(module, recorder);
}

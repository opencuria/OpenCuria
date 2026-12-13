import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import { VOICE_BITS_PER_SECOND } from "@opencuria/chat-core/voiceInput";
import { __files } from "../platform/test-mocks/expo-file-system";
import { requestMicrophone, startVoiceCapture } from "./voiceRecorder";

interface Permission {
  granted: boolean;
  canAskAgain: boolean;
}

interface Status {
  durationMillis: number;
  metering?: number;
  isRecording: boolean;
  canRecord: boolean;
  url: string | null;
  hasError?: boolean;
  mediaServicesDidReset?: boolean;
}

const native = vi.hoisted(() => {
  /** The native recorder: records until stopped, then has its file. */
  class Recorder {
    status: Status = {
      durationMillis: 0,
      metering: -20,
      isRecording: true,
      canRecord: true,
      url: null,
    };
    isRecording = true;
    uri: string | null = "file:///cache/rec.m4a";
    statusListener: ((status: Status) => void) | null = null;
    readonly removeListener = vi.fn();
    readonly prepareToRecordAsync = vi.fn(() =>
      state.failPrepare
        ? Promise.reject(new Error("Microphone busy"))
        : Promise.resolve(),
    );
    readonly record = vi.fn();
    readonly stop = vi.fn(() => {
      this.isRecording = false;
      return Promise.resolve();
    });
    readonly release = vi.fn();

    constructor(readonly options: Record<string, unknown>) {
      state.recorders.push(this);
    }

    getStatus(): Status {
      return this.status;
    }

    addListener(_event: string, listener: (status: Status) => void) {
      this.statusListener = listener;
      return { remove: this.removeListener };
    }
  }
  const recorders: Recorder[] = [];
  const current: Permission = { granted: false, canAskAgain: true };
  const requested: Permission = { granted: true, canAskAgain: true };
  const state = {
    OS: "ios",
    failPrepare: false,
    recorders,
    current,
    requested,
    /** Keep-awake answers: a plain promise, so a rejection stays unhandled unless caught. */
    keepAwakeRejects: false,
  };
  return { Recorder, state };
});

const audio = vi.hoisted(() => ({
  setAudioModeAsync: vi.fn<(mode: object) => Promise<void>>(() =>
    Promise.resolve(),
  ),
  requestRecordingPermissionsAsync: vi.fn(),
}));
const keepAwake = vi.hoisted(() => ({
  activations: [] as string[],
  deactivations: [] as string[],
}));

vi.mock("react-native", () => ({
  Platform: {
    get OS() {
      return native.state.OS;
    },
  },
}));
/** expo-audio as the tests' native module offers it. */
const expoAudio = vi.hoisted(() => () => ({
  getRecordingPermissionsAsync: () => Promise.resolve(native.state.current),
  requestRecordingPermissionsAsync: audio.requestRecordingPermissionsAsync,
  setAudioModeAsync: audio.setAudioModeAsync,
  AudioModule: { AudioRecorder: native.Recorder },
  IOSOutputFormat: { MPEG4AAC: "aac " },
  AudioQuality: { HIGH: 96 },
}));
vi.mock("expo-audio", expoAudio);
vi.mock("expo-keep-awake", () => ({
  activateKeepAwakeAsync: (tag: string) => {
    keepAwake.activations.push(tag);
    return Promise.resolve();
  },
  deactivateKeepAwake: (tag: string) => {
    keepAwake.deactivations.push(tag);
    return native.state.keepAwakeRejects
      ? Promise.reject(new Error("No activity"))
      : Promise.resolve();
  },
}));

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
const recorder = () => {
  const last = native.state.recorders.at(-1);
  if (!last) throw new Error("No recorder was created.");
  return last;
};
const RELEASED = { allowsRecording: false, interruptionMode: "mixWithOthers" };

beforeEach(() => {
  Object.assign(native.state, {
    OS: "ios",
    failPrepare: false,
    recorders: [],
    current: { granted: false, canAskAgain: true },
    requested: { granted: true, canAskAgain: true },
    keepAwakeRejects: false,
  });
  keepAwake.activations = [];
  keepAwake.deactivations = [];
  __files.clear();
  vi.clearAllMocks();
  audio.requestRecordingPermissionsAsync.mockImplementation(() =>
    Promise.resolve(native.state.requested),
  );
});

// The screen stays on once expo-keep-awake has loaded (import()), which can
// take longer than a timer turn on a busy machine: every capture a test
// started has turned it on before the next test resets the records.
afterEach(async () => {
  const started = native.state.recorders.filter(
    (each) => each.record.mock.calls.length > 0,
  ).length;
  await vi.waitFor(() => {
    expect(keepAwake.activations).toHaveLength(started);
  });
});

describe("requestMicrophone", () => {
  it("is granted without asking when it was granted before", async () => {
    native.state.current = { granted: true, canAskAgain: true };
    await expect(requestMicrophone()).resolves.toBe("granted");
    expect(audio.requestRecordingPermissionsAsync).not.toHaveBeenCalled();
  });

  it("asks and reports the answer", async () => {
    await expect(requestMicrophone()).resolves.toBe("granted");
    native.state.requested = { granted: false, canAskAgain: true };
    await expect(requestMicrophone()).resolves.toBe("denied");
    expect(audio.requestRecordingPermissionsAsync).toHaveBeenCalledTimes(2);
  });

  it("is blocked when only Settings can allow it", async () => {
    native.state.current = { granted: false, canAskAgain: false };
    await expect(requestMicrophone()).resolves.toBe("blocked");
    expect(audio.requestRecordingPermissionsAsync).not.toHaveBeenCalled();
    native.state.current = { granted: false, canAskAgain: true };
    native.state.requested = { granted: false, canAskAgain: false };
    await expect(requestMicrophone()).resolves.toBe("blocked");
  });

  it("is unavailable in a build without the audio module", async () => {
    vi.resetModules();
    vi.doMock("expo-audio", () => {
      throw new Error("Cannot find native module 'ExpoAudio'");
    });
    // The module imported above loads expo-audio on first use, which may
    // come after this test: give it the tests' module again.
    onTestFinished(() => {
      vi.doMock("expo-audio", expoAudio);
    });
    const isolated = await import("./voiceRecorder");
    await expect(isolated.requestMicrophone()).resolves.toBe("unavailable");
    await expect(isolated.startVoiceCapture()).rejects.toThrow(
      "Dictation needs an updated app.",
    );
  });
});

describe("startVoiceCapture", () => {
  it("records mono AAC speech, pauses other audio and keeps the screen on", async () => {
    await startVoiceCapture();
    expect(audio.setAudioModeAsync).toHaveBeenCalledWith({
      allowsRecording: true,
      playsInSilentMode: true,
      interruptionMode: "doNotMix",
    });
    expect(recorder().options).toEqual({
      extension: ".m4a",
      sampleRate: 44_100,
      numberOfChannels: 1,
      bitRate: VOICE_BITS_PER_SECOND,
      isMeteringEnabled: true,
      outputFormat: "aac ",
      audioQuality: 96,
    });
    expect(recorder().prepareToRecordAsync).toHaveBeenCalled();
    expect(recorder().record).toHaveBeenCalled();
    await vi.waitFor(() => {
      expect(keepAwake.activations).toEqual(["opencuria-dictation"]);
    });
  });

  it("keeps an open app's sounds playing when asked to", async () => {
    await startVoiceCapture({ mixWithOthers: true });
    expect(audio.setAudioModeAsync).toHaveBeenCalledWith(
      expect.objectContaining({ interruptionMode: "mixWithOthers" }),
    );
  });

  it("uses Android's encoder names on Android", async () => {
    native.state.OS = "android";
    await startVoiceCapture();
    expect(recorder().options).toMatchObject({
      outputFormat: "mpeg4",
      audioEncoder: "aac",
    });
    expect(recorder().options).not.toHaveProperty("audioQuality");
  });

  it("gives the session back when the recorder cannot start", async () => {
    native.state.failPrepare = true;
    await expect(startVoiceCapture()).rejects.toThrow("Microphone busy");
    expect(recorder().release).toHaveBeenCalled();
    expect(recorder().record).not.toHaveBeenCalled();
    expect(keepAwake.deactivations).toEqual(["opencuria-dictation"]);
    expect(audio.setAudioModeAsync).toHaveBeenLastCalledWith(RELEASED);
    await flush();
    expect(keepAwake.activations).toEqual([]);
  });
});

describe("a running capture", () => {
  it("reports duration, level and whether it still records", async () => {
    const capture = await startVoiceCapture();
    recorder().status = { ...recorder().status, durationMillis: 1_500 };
    expect(capture.sample()).toEqual({
      durationMs: 1_500,
      decibels: -20,
      recording: true,
    });
    // Paused by a call: the platform reports 0 and no level.
    recorder().status = {
      ...recorder().status,
      durationMillis: 0,
      metering: Number.NaN,
      isRecording: false,
    };
    expect(capture.sample()).toEqual({
      durationMs: 1_500,
      decibels: null,
      recording: false,
    });
  });

  it("stops into its file and gives the session back", async () => {
    const capture = await startVoiceCapture();
    recorder().status = { ...recorder().status, durationMillis: 4_200 };
    await expect(capture.stop()).resolves.toEqual({
      uri: "file:///cache/rec.m4a",
      durationMs: 4_200,
    });
    expect(recorder().stop).toHaveBeenCalledTimes(1);
    expect(recorder().release).toHaveBeenCalledTimes(1);
    expect(recorder().removeListener).toHaveBeenCalled();
    expect(keepAwake.deactivations).toEqual(["opencuria-dictation"]);
    expect(audio.setAudioModeAsync).toHaveBeenLastCalledWith(RELEASED);
  });

  it("measures the time since its start when the platform reported none", async () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(10_000);
    const capture = await startVoiceCapture();
    now.mockReturnValue(13_000);
    await expect(capture.stop()).resolves.toMatchObject({ durationMs: 3_000 });
    now.mockRestore();
  });

  it("does not stop a recorder that already ended, and reads the status URL", async () => {
    const capture = await startVoiceCapture();
    const ended = recorder();
    ended.isRecording = false;
    ended.uri = null;
    ended.status = {
      ...ended.status,
      canRecord: false,
      url: "file:///cache/other.m4a",
    };
    await expect(capture.stop()).resolves.toMatchObject({
      uri: "file:///cache/other.m4a",
    });
    expect(ended.stop).not.toHaveBeenCalled();
  });

  it("stops a recorder that can still record although it paused", async () => {
    const capture = await startVoiceCapture();
    recorder().isRecording = false;
    await capture.stop();
    expect(recorder().stop).toHaveBeenCalledTimes(1);
  });

  it("fails without a file, after giving the session back", async () => {
    const capture = await startVoiceCapture();
    recorder().uri = null;
    await expect(capture.stop()).rejects.toThrow("The recording has no file.");
    expect(audio.setAudioModeAsync).toHaveBeenLastCalledWith(RELEASED);
  });

  it("deletes its file when cancelled", async () => {
    __files.set("file:///cache/rec.m4a", { data: "aac", encoding: "utf8" });
    const capture = await startVoiceCapture();
    await capture.cancel();
    expect(__files.has("file:///cache/rec.m4a")).toBe(false);
    expect(recorder().release).toHaveBeenCalled();
  });

  it("cancels quietly when there is no file to delete", async () => {
    const capture = await startVoiceCapture();
    await expect(capture.cancel()).resolves.toBeUndefined();
    const withoutFile = await startVoiceCapture();
    recorder().uri = null;
    await expect(withoutFile.cancel()).resolves.toBeUndefined();
  });

  it("tells its listeners when the system ends the recording, until it finished", async () => {
    const capture = await startVoiceCapture();
    const interrupted = vi.fn();
    const stopListening = capture.onInterrupted(interrupted);
    const emit = (status: Partial<Status>) => {
      recorder().statusListener?.({ ...recorder().status, ...status });
    };
    emit({});
    expect(interrupted).not.toHaveBeenCalled();
    emit({ hasError: true });
    emit({ mediaServicesDidReset: true });
    expect(interrupted).toHaveBeenCalledTimes(2);
    stopListening();
    emit({ hasError: true });
    expect(interrupted).toHaveBeenCalledTimes(2);
    const other = vi.fn();
    capture.onInterrupted(other);
    await capture.stop();
    emit({ hasError: true });
    expect(other).not.toHaveBeenCalled();
  });

  it("ignores a keep-awake release the platform rejects", async () => {
    const unhandled = vi.fn();
    process.on("unhandledRejection", unhandled);
    native.state.keepAwakeRejects = true;
    const capture = await startVoiceCapture();
    await expect(capture.stop()).resolves.toMatchObject({
      uri: "file:///cache/rec.m4a",
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    process.off("unhandledRejection", unhandled);
    expect(unhandled).not.toHaveBeenCalled();
  });
});

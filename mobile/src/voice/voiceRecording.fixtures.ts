/**
 * Doubles for starting recordings in Jest tests: where a finished recording
 * goes and the voice setup of a workspace.
 */
import { buildVoiceSettings } from "@opencuria/client/types/voice.fixtures";
import type { StartRecordingOptions } from "./voiceRecording";

type Target = StartRecordingOptions["shared"];
type Files = Target["files"];
type Add = Target["queue"]["add"];

/** Clip files and a queue that accept every recording. */
export function recordingTarget() {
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
      add: jest.fn<ReturnType<Add>, Parameters<Add>>(() => Promise.resolve()),
    },
  };
}

/** A client whose workspace has voice input set up, or not. */
export function voiceSetupClient(available = true) {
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

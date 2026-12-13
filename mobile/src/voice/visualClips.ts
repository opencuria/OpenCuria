import { File, UploadType } from "expo-file-system";
import { isRecord } from "@opencuria/chat-core/records";
import {
  recordingFramesDirectory,
  visualRecordingInput,
  type PointingResult,
  type RecordingTranscript,
} from "@opencuria/chat-core/visualRecording";
import type { VoiceTranscriptText } from "@opencuria/chat-core/voiceTranscriptions";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { ChatVoiceClip, VoiceClipFiles } from "./voiceClipStore";

/** A timeline this app saved: its pointers and frames are lists. */
function isPointingResult(value: unknown): value is PointingResult {
  return (
    isRecord(value) &&
    Array.isArray(value["pointers"]) &&
    Array.isArray(value["frames"])
  );
}

/** The frames and timeline a recording kept next to its audio. */
async function readVisualClip(
  files: VoiceClipFiles,
  clip: ChatVoiceClip,
): Promise<{
  result: PointingResult;
  frameUri: (path: string) => string;
} | null> {
  const raw = await files.visualTimeline(clip).catch(() => null);
  if (!raw) return null;
  let result: unknown;
  try {
    result = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isPointingResult(result)) return null;
  const directory = await files.visualUri(clip);
  return {
    result,
    frameUri: (path) => files.visualFrameUri(directory, path),
  };
}

/** The transcript as a saved recording carries it. */
function recordingTranscript(
  transcript: VoiceTranscriptText,
): RecordingTranscript {
  const { raw_text, cleanup_warning, speech_model, cleanup_model } = transcript;
  return {
    text: transcript.text,
    segments: transcript.segments ?? [],
    timing: transcript.timing ?? "approximate",
    ...(raw_text === undefined ? {} : { raw_text }),
    ...(cleanup_warning === undefined ? {} : { cleanup_warning }),
    ...(speech_model === undefined ? {} : { speech_model }),
    ...(cleanup_model === undefined ? {} : { cleanup_model }),
  };
}

function uploadError(status: number, body: string): Error {
  let detail = "";
  try {
    const payload = JSON.parse(body) as { detail?: unknown };
    if (typeof payload.detail === "string") detail = payload.detail;
  } catch {
    // Not JSON.
  }
  return Object.assign(
    new Error(
      detail ||
        `A frame of the app recording could not be uploaded (${String(status)}).`,
    ),
    { status },
  );
}

/** The calls of the client a clip with visuals needs. */
export interface VisualClipClient {
  files: Pick<OpenCuriaClient["files"], "createUpload">;
  voice: Pick<OpenCuriaClient["voice"], "saveRecording">;
}

/** A clip with visuals, its files on this device and where they go. */
export interface VisualClipSource {
  client: VisualClipClient;
  files: VoiceClipFiles;
  clip: ChatVoiceClip;
}

/** Uploads the frames that are still there; returns the uploaded ones. */
async function uploadFrames(
  { client, clip }: VisualClipSource,
  stored: NonNullable<Awaited<ReturnType<typeof readVisualClip>>>,
  directory: string,
  signal: AbortSignal,
): Promise<PointingResult["frames"]> {
  const frames: PointingResult["frames"] = [];
  for (const frame of stored.result.frames) {
    if (signal.aborted) throw signal.reason ?? new Error("Cancelled.");
    const file = new File(stored.frameUri(frame.path));
    if (!file.exists) continue;
    const target = await client.files.createUpload(
      clip.workspaceId,
      {
        directory,
        filename: frame.path.slice(frame.path.lastIndexOf("/") + 1),
        size: file.size,
        conflict: "replace",
      },
      signal,
    );
    const response = await file.upload(target.uploadUrl, {
      httpMethod: "PUT",
      uploadType: UploadType.BINARY_CONTENT,
      headers: { "Content-Type": "image/jpeg" },
    });
    if (response.status !== 201)
      throw uploadError(response.status, response.body);
    frames.push(frame);
  }
  return frames;
}

/**
 * Upload a recording's frames (an app's screen; pictures and files need
 * none) into the workspace and save its timeline beside the transcript;
 * resolves to the transcript with the timeline's path. Frames are replaced on
 * a retry, so a repeated attempt is harmless. A clip whose timeline is gone
 * keeps its text without one.
 */
export async function attachVisualClip(
  source: VisualClipSource,
  transcript: VoiceTranscriptText,
  signal: AbortSignal,
): Promise<VoiceTranscriptText> {
  const { client, files, clip } = source;
  const visual = clip.visual;
  if (!visual) return transcript;
  const stored = await readVisualClip(files, clip);
  if (!stored) return transcript;
  const directory = recordingFramesDirectory(visual.recordingId);
  const frames = await uploadFrames(source, stored, directory, signal);
  const saved = await client.voice.saveRecording(
    clip.workspaceId,
    visualRecordingInput({
      recordingId: visual.recordingId,
      durationMs: clip.durationMs,
      transcript: recordingTranscript(transcript),
      result: { ...stored.result, frames },
    }),
    signal,
  );
  return { ...transcript, recording_path: saved.path };
}

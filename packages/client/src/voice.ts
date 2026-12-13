import { VOICE_TRANSCRIBE_TIMEOUT_MS } from "@opencuria/chat-core/voiceInput";
import type { ApiClient } from "./api";
import type { VoiceRecordingInput, VoiceTranscribeInput } from "./types/voice";

const WORKSPACE_VOICE = "/workspaces/{workspace_id}/voice/" as const;

/** Workspace-scoped dictation; credentials and model calls stay server-side. */
export function createVoiceApi(getApi: () => ApiClient) {
  const at = (workspaceId: string) => ({ workspace_id: workspaceId });
  return {
    /** Whether dictation is set up, and the recording limits. */
    config: (workspaceId: string, signal?: AbortSignal) =>
      getApi().get(`${WORKSPACE_VOICE}config/`, {
        path: at(workspaceId),
        signal,
      }),
    /**
     * Transcribe and clean one recording. Speech models and cleanup may take
     * minutes; the caller's signal usually ends the attempt first.
     */
    transcribe: (
      workspaceId: string,
      input: VoiceTranscribeInput,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${WORKSPACE_VOICE}transcribe/`, {
        path: at(workspaceId),
        body: input,
        signal,
        timeoutMs: VOICE_TRANSCRIBE_TIMEOUT_MS + 10_000,
      }),
    /** Save a pointing manifest in the workspace; returns its path. */
    saveRecording: (
      workspaceId: string,
      input: VoiceRecordingInput,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${WORKSPACE_VOICE}recordings/`, {
        path: at(workspaceId),
        body: input,
        signal,
      }),
  };
}

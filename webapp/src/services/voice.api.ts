/** Workspace-scoped voice input; credentials and model calls stay server-side. */
import { createAgentSettingsApi } from '@opencuria/client/settings'
import { createVoiceApi } from '@opencuria/client/voice'
import type {
  VoiceRecordingInput,
  VoiceSettings,
  VoiceTranscribeInput,
  VoiceTranscript,
} from '@opencuria/client/types/voice'
import { getApiClient } from './api'

export type VoiceConfig = VoiceSettings

/** Organization voice capabilities for provider settings, without a workspace. */
export const { getVoiceSettings } = createAgentSettingsApi(getApiClient)
const voice = createVoiceApi(getApiClient)

export function getVoiceConfig(workspaceId: string, signal?: AbortSignal): Promise<VoiceConfig> {
  return voice.config(workspaceId, signal)
}
export function transcribeVoice(
  workspaceId: string,
  payload: VoiceTranscribeInput,
  signal?: AbortSignal,
): Promise<VoiceTranscript> {
  return voice.transcribe(workspaceId, payload, signal)
}
export function saveVoiceRecording(
  workspaceId: string,
  payload: VoiceRecordingInput,
  signal?: AbortSignal,
): Promise<{ path: string }> {
  return voice.saveRecording(workspaceId, payload, signal)
}

/** One recording can be controlled from the composer or an open viewer dialog. */
import { shallowRef } from 'vue'

/** Why processing pauses before its next attempt; the recording is kept meanwhile. */
export interface VoiceWaitNotice {
  /** No connection to the server, as opposed to a server that answered with a failure. */
  offline: boolean
  message: string
}

export interface VoiceCaptureControls {
  workspaceId: string
  state: 'requesting' | 'recording' | 'processing' | 'error'
  /** Recent microphone levels (0..1), oldest first, for the live waveform. */
  levels: readonly number[]
  waiting?: VoiceWaitNotice | null
  /** Finish recording and insert the transcript into the composer for editing. */
  stop: () => void
  /** Finish recording and send the transcript as soon as it is ready. */
  send: () => void
  /** Discard the recording without transcribing it. */
  cancel: () => void
}
export const voiceCaptureControls = shallowRef<VoiceCaptureControls | null>(null)

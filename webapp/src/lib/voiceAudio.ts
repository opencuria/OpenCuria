/** Observe microphone energy without changing or trimming the recorded waveform. */
import { voiceLevelFromRms, voiceRmsHasSignal } from '@opencuria/chat-core/voiceInput'

export interface VoiceAudioMonitor {
  sample(): number
  hasSignal(): boolean | null
  close(): void
}

/** Silence gating is deliberately conservative; unsupported/suspended meters opt out. */
export function monitorVoiceAudio(stream: MediaStream): VoiceAudioMonitor | null {
  if (typeof AudioContext === 'undefined') return null
  let context: AudioContext | null = null
  try {
    const audio = new AudioContext()
    context = audio
    const source = audio.createMediaStreamSource(stream)
    const analyser = audio.createAnalyser()
    analyser.fftSize = 2048
    source.connect(analyser)
    const samples = new Float32Array(analyser.fftSize)
    let measured = false
    let signal = false
    let closed = false
    // No output connection: never play the user's microphone back to them.
    void audio.resume().catch(() => undefined)
    return {
      sample() {
        if (closed || audio.state !== 'running') return 0
        analyser.getFloatTimeDomainData(samples)
        measured = true
        const rms = Math.sqrt(
          samples.reduce((sum, value) => sum + value * value, 0) / samples.length,
        )
        // Only reject near-digital silence. This is not a speech classifier and
        // must not drop quiet speech or change alignment with desktop events.
        if (voiceRmsHasSignal(rms)) signal = true
        return voiceLevelFromRms(rms)
      },
      hasSignal: () => (measured ? signal : null),
      close() {
        if (closed) return
        closed = true
        source.disconnect()
        analyser.disconnect()
        void audio.close().catch(() => undefined)
      },
    }
  } catch {
    if (context) void context.close().catch(() => undefined)
    return null
  }
}

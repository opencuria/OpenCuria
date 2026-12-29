/** Bounded, cancellable microphone lifecycle shared by the voice composer UI. */
import { errorMessage } from '@opencuria/client/failures'
import { computed, onBeforeUnmount, ref, shallowRef, type Ref, type ShallowRef } from 'vue'
import {
  VOICE_BITS_PER_SECOND,
  VOICE_LEVEL_INTERVAL_MS,
  VOICE_MAX_AUDIO_BYTES,
  VOICE_MAX_DURATION_MS,
  appendVoiceLevel,
  voiceRecordingLimits,
  voiceRecordingProblem,
} from '@opencuria/chat-core/voiceInput'
import {
  VoiceTranscriptionError,
  runVoiceTranscription,
  type VoiceConnectivity,
  type VoiceWait,
} from '@opencuria/chat-core/voiceTranscriptions'
import { fileToBase64 } from '@/lib/chatUpload'
import { createSecureUuid } from '@/lib/secureUuid'
import { definedProps } from '@/lib/utils'
import { monitorVoiceAudio, type VoiceAudioMonitor } from '@/lib/voiceAudio'
import type { VoiceWaitNotice } from '@/lib/voiceCaptureControls'
import type { PointingResult } from '@opencuria/chat-core/visualRecording'
import { startPointing } from '@/services/voicePointing'
import { saveVoiceRecording, transcribeVoice } from '@/services/voice.api'
import type { VoiceTranscript } from '@opencuria/client/types/voice'

type VoiceState = 'idle' | 'requesting' | 'recording' | 'processing' | 'error'
type VoicePointing = ReturnType<typeof startPointing>

/** The reactive state the voice composer shows. */
interface VoiceView {
  state: Ref<VoiceState>
  error: Ref<string>
  warning: Ref<string>
  elapsedMs: Ref<number>
  audioLevel: Ref<number>
  audioLevels: ShallowRef<readonly number[]>
  audio: ShallowRef<Blob | null>
  pointingFailed: Ref<boolean>
  /** Processing waits before its next attempt; the recording stays in memory. */
  waiting: ShallowRef<VoiceWaitNotice | null>
}

interface VoiceStartOptions {
  workspaceId: string
  maxDurationMs?: number
  maxAudioBytes?: number
}

/** What a stopped recording hands to processing. */
interface StoppedRecording {
  visual: VoicePointing | null
  result: PointingResult | null | undefined
  mime: string
  hasSignal: boolean | null
}

/**
 * The browser parts voice input reads. Insecure origins have no `mediaDevices`
 * (the DOM types claim otherwise), so every part is optional here.
 */
interface VoiceBrowser {
  navigator?: { onLine?: boolean; mediaDevices?: { getUserMedia?: unknown } }
  isSecureContext?: boolean
}

const browser: VoiceBrowser = globalThis

// The meter scales RMS by 12; ignore low background energy when pacing visuals.
const VISUAL_AUDIO_ACTIVITY_LEVEL = 0.03
const FINALIZE_TIMEOUT_MS = 10_000
const RECORDER_MIME_TYPES = [
  'audio/webm;codecs=opus',
  'audio/mp4',
  'audio/ogg;codecs=opus',
  'audio/webm',
]
const MICROPHONE_CONSTRAINTS: MediaStreamConstraints = {
  audio: {
    channelCount: 1,
    echoCancellation: true,
    noiseSuppression: true,
    autoGainControl: true,
  },
}
const APPROXIMATE_TIMING =
  'The speech model returned no phrase timestamps. The pointing recording has only approximate speech timing.'

let microphoneOwner: symbol | null = null

/**
 * Retries as soon as the browser regains its network. Attempts never wait for
 * `navigator.onLine`: browsers may report offline while the server is reachable
 * (VPNs, some Linux setups), and a truly offline attempt fails at once.
 */
const browserConnectivity: VoiceConnectivity = {
  online: () => true,
  watch(listener) {
    const online = () => {
      listener(true)
    }
    const offline = () => {
      listener(false)
    }
    globalThis.addEventListener('online', online)
    globalThis.addEventListener('offline', offline)
    return () => {
      globalThis.removeEventListener('online', online)
      globalThis.removeEventListener('offline', offline)
    }
  },
}

function canGetUserMedia(): boolean {
  return typeof browser.navigator?.mediaDevices?.getUserMedia === 'function'
}

export function voiceSupported(): boolean {
  return canGetUserMedia() && typeof MediaRecorder !== 'undefined'
}

/** Explain browser capabilities without imposing a protocol restriction in the app. */
export function voiceUnavailableReason(): string {
  if (voiceSupported()) return ''
  if (browser.isSecureContext === false && !canGetUserMedia()) {
    return 'Your browser blocks microphone access at this HTTP address. Open OpenCuria via http://localhost or allow this origin in your browser settings.'
  }
  return 'This browser does not provide microphone recording. Use a browser with getUserMedia and MediaRecorder support.'
}

function createRecorder(stream: MediaStream): MediaRecorder {
  const mimeType = RECORDER_MIME_TYPES.find((mime) => MediaRecorder.isTypeSupported(mime))
  return new MediaRecorder(stream, {
    ...(mimeType ? { mimeType } : {}),
    audioBitsPerSecond: VOICE_BITS_PER_SECOND,
  })
}

function stopTracks(stream: MediaStream): void {
  stream.getTracks().forEach((track) => {
    track.stop()
  })
}

function microphoneError(cause: unknown): string {
  return cause instanceof DOMException && cause.name === 'NotAllowedError'
    ? 'Microphone access was denied. Allow it in your browser settings and try again.'
    : 'The microphone could not be opened. Check that it is connected and available.'
}

function processingError(cause: unknown): string {
  if (cause instanceof VoiceTranscriptionError) return cause.failure.message
  return errorMessage(cause, 'Voice input could not be processed. Retry or discard the recording.')
}

/** What the composer shows while a transcription waits for its next attempt. */
function waitNotice(wait: VoiceWait | null): VoiceWaitNotice | null {
  if (!wait) return null
  if (wait.failure.kind !== 'offline') {
    // The server answered: show its reason instead of blaming the connection.
    const reason = wait.failure.message.trim()
    return {
      offline: false,
      message: `${/[.!?…]$/.test(reason) ? reason : `${reason}.`} Trying again…`,
    }
  }
  return {
    offline: true,
    message:
      browser.navigator?.onLine === false
        ? 'Waiting for connection… The recording is kept.'
        : 'OpenCuria could not be reached. Trying again… The recording is kept.',
  }
}

function stopError(cause: unknown): string {
  return errorMessage(cause, 'The pointing recording could not be saved. Please try again.')
}

function cleanupWarning(transcript: VoiceTranscript, pointing: PointingResult | null): string {
  const timing = pointing && transcript.timing === 'approximate' ? APPROXIMATE_TIMING : ''
  return [transcript.cleanup_warning, timing].filter(Boolean).join(' ')
}

/** `promise`, rejected with `message` after `ms`; `clear` stops the timer. */
function withTimeout<T>(
  promise: Promise<T>,
  ms: number,
  message: string,
): { promise: Promise<T>; clear: () => void } {
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(new Error(message))
    }, ms)
  })
  return {
    promise: Promise.race([promise, timeout]),
    clear: () => {
      clearTimeout(timer)
    },
  }
}

function createVoiceView(): VoiceView {
  return {
    state: ref<VoiceState>('idle'),
    error: ref(''),
    warning: ref(''),
    elapsedMs: ref(0),
    audioLevel: ref(0),
    audioLevels: shallowRef<readonly number[]>([]),
    audio: shallowRef<Blob | null>(null),
    pointingFailed: ref(false),
    waiting: shallowRef<VoiceWaitNotice | null>(null),
  }
}

/** One composer's microphone: at most one recording, processed into a transcript. */
class VoiceSession {
  private readonly owner = Symbol('voice')
  /** Bumped by cancel(); work of an older generation stops touching the state. */
  private generation = 0
  private stream: MediaStream | null = null
  private audioMonitor: VoiceAudioMonitor | null = null
  private recorder: MediaRecorder | null = null
  private timer: ReturnType<typeof setInterval> | null = null
  private controller: AbortController | null = null
  private pointing: VoicePointing | null = null
  private pointingResult: PointingResult | null = null
  private transcript: VoiceTranscript | null = null
  private visualError: Error | null = null
  private workspaceId = ''
  private recordingId = ''
  private origin = 0
  private durationMs = 0
  private limitDuration = VOICE_MAX_DURATION_MS
  private limitBytes = VOICE_MAX_AUDIO_BYTES
  private chunks: Blob[] = []
  private bytes = 0
  private stopped: Promise<void> | null = null
  private resolveStopped: (() => void) | null = null

  constructor(
    private readonly view: VoiceView,
    private readonly onResult: (text: string, path?: string) => void,
  ) {}

  private readonly onVisibility = (): void => {
    // Hidden tabs throttle pointer/frame timers. Finish at the actual boundary.
    if (document.visibilityState === 'hidden' && this.view.state.value === 'recording')
      void this.stop()
  }

  private releaseMicrophone(): void {
    if (this.timer) clearInterval(this.timer)
    this.timer = null
    document.removeEventListener('visibilitychange', this.onVisibility)
    this.stream?.getTracks().forEach((track) => {
      track.onended = null
      track.stop()
    })
    this.stream = null
    this.audioMonitor?.close()
    this.audioMonitor = null
    this.view.audioLevel.value = 0
  }

  private sampleAudio(): void {
    const level = this.audioMonitor?.sample() ?? 0
    this.view.audioLevel.value = level
    this.view.audioLevels.value = appendVoiceLevel(this.view.audioLevels.value, level)
    // Unknown audio must not be interpreted as silence. This only controls
    // screenshot cadence; the complete microphone waveform is always retained.
    const signal = this.audioMonitor?.hasSignal() ?? null
    if (signal === null || level >= VISUAL_AUDIO_ACTIVITY_LEVEL) this.pointing?.audioActivity()
  }

  private detachRecorder(): void {
    const recorder = this.recorder
    if (recorder) {
      recorder.ondataavailable = null
      recorder.onstop = null
      recorder.onerror = null
      if (recorder.state !== 'inactive') recorder.stop()
    }
    this.resolveStopped?.()
    this.resolveStopped = null
    this.recorder = null
  }

  private resetView(): void {
    this.view.audio.value = null
    this.view.audioLevels.value = []
    this.view.pointingFailed.value = false
    this.view.waiting.value = null
    this.view.state.value = 'idle'
    this.view.error.value = ''
    this.view.warning.value = ''
  }

  cancel(): void {
    this.generation++
    this.controller?.abort()
    this.controller = null
    this.pointing?.cancel()
    this.pointing = null
    this.detachRecorder()
    this.releaseMicrophone()
    if (microphoneOwner === this.owner) microphoneOwner = null
    this.chunks = []
    this.bytes = 0
    this.transcript = null
    this.pointingResult = null
    this.visualError = null
    this.resetView()
  }

  /** The new recording's ID, or null (with the reason shown) when none can start. */
  private admit(): string | null {
    if (this.view.state.value !== 'idle') return null
    if (microphoneOwner) {
      this.view.error.value = 'Another voice recording is already active.'
      return null
    }
    if (!voiceSupported()) {
      this.view.error.value = voiceUnavailableReason()
      return null
    }
    this.cancel()
    const id = createSecureUuid()
    if (!id) this.view.error.value = 'Secure voice recording IDs are unavailable in this browser.'
    return id
  }

  private applyLimits(options: VoiceStartOptions): void {
    const limits = voiceRecordingLimits(
      definedProps({
        max_duration_ms: options.maxDurationMs,
        max_audio_bytes: options.maxAudioBytes,
      }),
    )
    this.limitDuration = limits.maxDurationMs
    this.limitBytes = limits.maxAudioBytes
  }

  async start(options: VoiceStartOptions): Promise<void> {
    const id = this.admit()
    if (!id) return
    const current = this.generation
    microphoneOwner = this.owner
    this.workspaceId = options.workspaceId
    this.applyLimits(options)
    this.view.state.value = 'requesting'
    try {
      const acquired = await navigator.mediaDevices.getUserMedia(MICROPHONE_CONSTRAINTS)
      if (current !== this.generation) {
        stopTracks(acquired)
        return
      }
      this.record(acquired, id, current)
    } catch (cause) {
      if (current !== this.generation) return
      this.cancel()
      this.view.error.value = microphoneError(cause)
    }
  }

  private record(acquired: MediaStream, id: string, current: number): void {
    this.stream = acquired
    this.audioMonitor = monitorVoiceAudio(acquired)
    const recorder = createRecorder(acquired)
    this.recorder = recorder
    this.recordingId = id
    this.origin = performance.now()
    this.durationMs = 0
    this.view.elapsedMs.value = 0
    this.stopped = new Promise<void>((resolve) => {
      this.resolveStopped = resolve
    })
    this.wireRecorder(recorder, current)
    this.pointing = this.beginPointing()
    recorder.start(1000)
    this.view.state.value = 'recording'
    this.watchMicrophone(acquired)
  }

  private wireRecorder(recorder: MediaRecorder, current: number): void {
    recorder.ondataavailable = (event) => {
      this.collect(event.data, current)
    }
    recorder.onstop = () => {
      this.resolveStopped?.()
      this.resolveStopped = null
    }
    recorder.onerror = () => {
      this.cancel()
      this.view.error.value = 'The microphone recording failed. Please try again.'
    }
  }

  private collect(data: Blob, current: number): void {
    if (current !== this.generation || !data.size) return
    this.bytes += data.size
    if (this.bytes > this.limitBytes) {
      this.cancel()
      this.view.error.value =
        'The recording exceeded the audio size limit. Please record a shorter message.'
      return
    }
    this.chunks.push(data)
    if (this.bytes >= this.limitBytes * 0.9 && this.view.state.value === 'recording')
      void this.stop()
  }

  private beginPointing(): VoicePointing | null {
    try {
      // Passive until the speaker points at an image or desktop; never blocks dictation.
      return startPointing(this.workspaceId, this.recordingId, this.origin)
    } catch {
      return null
    }
  }

  private watchMicrophone(acquired: MediaStream): void {
    acquired.getAudioTracks().forEach((track) => {
      track.onended = () => {
        if (this.view.state.value === 'recording') void this.stop()
      }
    })
    document.addEventListener('visibilitychange', this.onVisibility)
    this.timer = setInterval(() => {
      this.tick()
    }, VOICE_LEVEL_INTERVAL_MS)
  }

  private tick(): void {
    this.sampleAudio()
    const elapsed = Math.min(Math.round(performance.now() - this.origin), this.limitDuration)
    this.view.elapsedMs.value = elapsed
    if (elapsed >= this.limitDuration) void this.stop()
  }

  /** The transcript of `recording`, or null when the recording was cancelled meanwhile. */
  private async transcribe(
    recording: Blob,
    current: number,
    signal: AbortSignal,
  ): Promise<VoiceTranscript | null> {
    const file = new File([recording], 'dictation', { type: recording.type })
    const encoded = await fileToBase64(file)
    if (current !== this.generation) return null
    // Lost connections are retried once the browser is online again.
    const result = await runVoiceTranscription({
      transcribe: (requestSignal) =>
        transcribeVoice(
          this.workspaceId,
          { audio_base64: encoded, mime_type: recording.type, duration_ms: this.durationMs },
          requestSignal,
        ),
      signal,
      connectivity: browserConnectivity,
      onWait: (wait) => {
        if (current === this.generation) this.view.waiting.value = waitNotice(wait)
      },
    })
    return current === this.generation ? result : null
  }

  /** Saves the pointing recording next to the transcript; its manifest path, if any. */
  private async savePointing(
    transcript: VoiceTranscript,
    signal: AbortSignal,
  ): Promise<string | undefined> {
    if (!this.pointingResult) return undefined
    const saved = await saveVoiceRecording(
      this.workspaceId,
      {
        ...transcript,
        ...this.pointingResult,
        recording_id: this.recordingId,
        duration_ms: this.durationMs,
      },
      signal,
    )
    return saved.path
  }

  private async deliver(recording: Blob, current: number, signal: AbortSignal): Promise<void> {
    const transcript = this.transcript ?? (await this.transcribe(recording, current, signal))
    if (!transcript || current !== this.generation) return
    this.transcript = transcript
    if (this.visualError) throw this.visualError
    const path = await this.savePointing(transcript, signal)
    if (current !== this.generation) return
    const warning = cleanupWarning(transcript, this.pointingResult)
    this.cancel()
    this.view.warning.value = warning
    this.onResult(transcript.text, path)
  }

  private async process(): Promise<void> {
    const recording = this.view.audio.value
    if (!recording || !this.workspaceId) return
    const current = this.generation
    this.view.state.value = 'processing'
    this.view.error.value = ''
    const request = new AbortController()
    this.controller = request
    try {
      await this.deliver(recording, current, request.signal)
    } catch (cause) {
      if (current !== this.generation) return
      this.view.state.value = 'error'
      this.view.waiting.value = null
      this.view.error.value = processingError(cause)
    }
  }

  /** Whether the microphone heard anything, sampled once more at the end. */
  private finalSignal(): boolean | null {
    this.audioMonitor?.sample()
    return this.audioMonitor?.hasSignal() ?? null
  }

  private stopPointing(
    visual: VoicePointing,
    current: number,
  ): Promise<PointingResult | null | undefined> {
    return visual.stop().catch((cause: unknown) => {
      if (current !== this.generation) return undefined
      this.visualError =
        cause instanceof Error ? cause : new Error('The visual recording could not be saved.')
      this.view.pointingFailed.value = true
      return undefined
    })
  }

  private async finishRecording(stopped: StoppedRecording): Promise<void> {
    if (this.pointing === stopped.visual) this.pointing = null
    this.pointingResult = stopped.result ?? null
    const audio = new Blob(this.chunks, { type: stopped.mime })
    this.view.audio.value = audio
    this.chunks = []
    this.recorder = null
    const problem = voiceRecordingProblem({
      durationMs: this.durationMs,
      bytes: audio.size,
      hasSignal: stopped.hasSignal,
      maxAudioBytes: this.limitBytes,
    })
    if (problem) {
      this.cancel()
      this.view.error.value = problem
      return
    }
    await this.process()
  }

  async stop(): Promise<void> {
    const recorder = this.recorder
    if (this.view.state.value !== 'recording' || !recorder) return
    const current = this.generation
    this.view.state.value = 'processing'
    const hasSignal = this.finalSignal()
    const mime = recorder.mimeType
    // Freeze visual input before waiting for MediaRecorder's final asynchronous data.
    const visual = this.pointing
    const points = visual ? this.stopPointing(visual, current) : undefined
    this.durationMs = Math.min(Math.round(performance.now() - this.origin), this.limitDuration)
    this.view.elapsedMs.value = this.durationMs
    const finalized = withTimeout(
      this.stopped ?? Promise.resolve(),
      FINALIZE_TIMEOUT_MS,
      'The browser could not finish the recording. Please try again.',
    )
    try {
      recorder.stop()
      this.releaseMicrophone()
      const [, result] = await Promise.all([finalized.promise, points])
      finalized.clear()
      if (current !== this.generation) return
      await this.finishRecording({ visual, result, mime, hasSignal })
    } catch (cause) {
      if (current !== this.generation) return
      // A partial pointing capture must never be presented as a complete one.
      this.cancel()
      this.view.error.value = stopError(cause)
    } finally {
      finalized.clear()
    }
  }

  async useDictationOnly(): Promise<void> {
    if (!this.view.pointingFailed.value || this.view.state.value !== 'error') return
    this.visualError = null
    this.pointingResult = null
    this.view.pointingFailed.value = false
    await this.process()
  }

  async retry(): Promise<void> {
    if (this.view.state.value !== 'error' || this.view.pointingFailed.value) return
    await this.process()
  }
}

export function useVoiceInput(onResult: (text: string, path?: string) => void) {
  const view = createVoiceView()
  const session = new VoiceSession(view, onResult)
  onBeforeUnmount(() => {
    session.cancel()
  })
  return {
    ...view,
    busy: computed(() => view.state.value !== 'idle'),
    start: (options: VoiceStartOptions) => session.start(options),
    stop: () => session.stop(),
    retry: () => session.retry(),
    useDictationOnly: () => session.useDictationOnly(),
    cancel: () => {
      session.cancel()
    },
  }
}

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import { mount, type VueWrapper } from '@vue/test-utils'
import { useVoiceInput, voiceSupported, voiceUnavailableReason } from './useVoiceInput'
import { fileToBase64 } from '@/lib/chatUpload'
import { monitorVoiceAudio } from '@/lib/voiceAudio'
import { startPointing } from '@/services/voicePointing'
import { saveVoiceRecording, transcribeVoice } from '@/services/voice.api'
import { ApiRequestError } from '@opencuria/client/api'
import { type VoiceTranscript } from '@opencuria/client/types/voice'
import { buildVoiceTranscript } from '@opencuria/client/types/voice.fixtures'
import { ConnectionError } from '@opencuria/client/connection'
import { present } from '@/components/queries.fixtures'

vi.mock('@/lib/voiceAudio', () => ({ monitorVoiceAudio: vi.fn(() => null) }))
vi.mock('@/lib/chatUpload', () => ({ fileToBase64: vi.fn() }))
vi.mock('@/services/voicePointing', () => ({ startPointing: vi.fn() }))
vi.mock('@/services/voice.api', () => ({
  transcribeVoice: vi.fn(),
  saveVoiceRecording: vi.fn(),
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

// Final audio arrives asynchronously after stop(), as it does in browsers.
class FakeMediaRecorder {
  static instances: FakeMediaRecorder[] = []
  static isTypeSupported = vi.fn(() => true)
  state = 'inactive'
  mimeType: string
  ondataavailable: ((event: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  onerror: (() => void) | null = null
  finalChunk = 'final'
  start = vi.fn(() => {
    this.state = 'recording'
  })
  stop = vi.fn(() => {
    this.state = 'inactive'
    queueMicrotask(() => {
      this.emit(this.finalChunk)
      this.onstop?.()
    })
  })
  constructor(_stream: MediaStream, options?: { mimeType?: string }) {
    this.mimeType = options?.mimeType ?? 'audio/webm'
    FakeMediaRecorder.instances.push(this)
  }
  emit(text: string) {
    this.ondataavailable?.({ data: new Blob([text]) })
  }
}

interface Track {
  stop: ReturnType<typeof vi.fn>
  onended: (() => void) | null
}
function makeStream() {
  const track: Track = { stop: vi.fn(), onended: null }
  const stream = {
    getTracks: () => [track],
    getAudioTracks: () => [track],
  }
  return { stream, track }
}
const transcript: VoiceTranscript = buildVoiceTranscript({
  text: 'Clean text.',
  segments: [{ start_ms: 0, end_ms: 500, text: 'Clean text.', raw_text: '' }],
})
const options = { workspaceId: 'workspace-1' }
let now = 0
let getUserMedia: ReturnType<typeof vi.fn>
let media: ReturnType<typeof makeStream>
let wrappers: VueWrapper[] = []
let sessions: ReturnType<typeof useVoiceInput>[] = []

function create() {
  const onResult = vi.fn()
  let voice!: ReturnType<typeof useVoiceInput>
  wrappers.push(
    mount(
      defineComponent({
        setup() {
          voice = useVoiceInput(onResult)
          return () => null
        },
      }),
    ),
  )
  sessions.push(voice)
  return { voice, onResult }
}
async function settle() {
  // Flush async stop, conversion and provider continuations without real sleeps.
  for (let index = 0; index < 12; index++) await Promise.resolve()
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout'] })
  vi.spyOn(performance, 'now').mockImplementation(() => now)
  now = 0
  vi.clearAllMocks()
  vi.mocked(monitorVoiceAudio).mockReturnValue(null)
  FakeMediaRecorder.instances = []
  vi.stubGlobal('MediaRecorder', FakeMediaRecorder)
  media = makeStream()
  getUserMedia = vi.fn().mockResolvedValue(media.stream)
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
  vi.mocked(fileToBase64).mockResolvedValue('encoded-audio')
  vi.mocked(transcribeVoice).mockResolvedValue(transcript)
  vi.mocked(saveVoiceRecording).mockResolvedValue({
    path: '/workspace/.opencuria/recordings/id/manifest.json',
  })
  // Plain dictation by default: the passive observer saw no pointing.
  vi.mocked(startPointing).mockReturnValue({
    stop: vi.fn().mockResolvedValue(null),
    cancel: vi.fn(),
    audioActivity: vi.fn(),
  })
})
afterEach(() => {
  sessions.forEach((session) => {
    session.cancel()
  })
  sessions = []
  wrappers.forEach((wrapper) => {
    wrapper.unmount()
  })
  wrappers = []
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('voice browser capabilities', () => {
  it('explains the HTTP browser restriction before requesting microphone access', async () => {
    vi.stubGlobal('isSecureContext', false)
    vi.stubGlobal('navigator', {})
    expect(voiceSupported()).toBe(false)
    expect(voiceUnavailableReason()).toContain('http://localhost')
    const { voice } = create()
    await voice.start(options)
    expect(voice.error.value).toContain('browser blocks microphone')
    expect(voice.state.value).toBe('idle')
    expect(getUserMedia).not.toHaveBeenCalled()
  })

  it('reports missing cryptography before reserving or opening the microphone', async () => {
    vi.stubGlobal('crypto', {})
    const { voice } = create()
    await voice.start(options)
    expect(voice.error.value).toContain('Secure voice recording IDs are unavailable')
    expect(getUserMedia).not.toHaveBeenCalled()
    expect(voice.state.value).toBe('idle')
  })
})

describe('useVoiceInput microphone lifecycle', () => {
  it('rejects microphone silence without sending audio to the model', async () => {
    const close = vi.fn()
    vi.mocked(monitorVoiceAudio).mockReturnValue({ sample: () => 0, hasSignal: () => false, close })
    const { voice, onResult } = create()
    await voice.start(options)
    now = 2500
    await voice.stop()
    expect(voice.error.value).toContain('No microphone audio')
    expect(transcribeVoice).not.toHaveBeenCalled()
    expect(onResult).not.toHaveBeenCalled()
    expect(close).toHaveBeenCalledOnce()
    expect(media.track.stop).toHaveBeenCalledOnce()
  })

  it('reports permission denial and releases the shared microphone reservation', async () => {
    getUserMedia.mockRejectedValueOnce(new DOMException('Denied', 'NotAllowedError'))
    const { voice, onResult } = create()
    await voice.start(options)
    expect(voice.state.value).toBe('idle')
    expect(voice.error.value).toMatch(/denied/i)
    expect(onResult).not.toHaveBeenCalled()
    await voice.start(options)
    expect(voice.state.value).toBe('recording')
  })

  it('collects the final stop chunk and inserts the transcript exactly once on repeated stop', async () => {
    const { voice, onResult } = create()
    await voice.start(options)
    const recorder = present(FakeMediaRecorder.instances[0])
    recorder.emit('first')
    now = 1200
    await Promise.all([voice.stop(), voice.stop()])
    expect(recorder.stop).toHaveBeenCalledOnce()
    expect(media.track.stop).toHaveBeenCalledOnce()
    const file = present(vi.mocked(fileToBase64).mock.calls[0])[0]
    expect(file.size).toBe(new Blob(['firstfinal']).size)
    expect(transcribeVoice).toHaveBeenCalledWith(
      'workspace-1',
      {
        audio_base64: 'encoded-audio',
        mime_type: 'audio/webm;codecs=opus',
        duration_ms: 1200,
      },
      expect.any(AbortSignal),
    )
    expect(onResult).toHaveBeenCalledExactlyOnceWith('Clean text.', undefined)
    expect(voice.audio.value).toBeNull()
    expect(voice.state.value).toBe('idle')
  })

  it('ignores provider results after cancellation and aborts the request', async () => {
    const pending = deferred<VoiceTranscript>()
    vi.mocked(transcribeVoice).mockReturnValueOnce(pending.promise)
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    const stopping = voice.stop()
    await settle()
    const signal = present(present(vi.mocked(transcribeVoice).mock.calls[0])[2])
    voice.cancel()
    expect(signal.aborted).toBe(true)
    pending.resolve(transcript)
    await stopping
    expect(onResult).not.toHaveBeenCalled()
    expect(voice.state.value).toBe('idle')
  })

  it('keeps recorded audio after a network failure and retries without microphone access', async () => {
    vi.mocked(transcribeVoice).mockRejectedValueOnce(new Error('Provider unavailable'))
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    await voice.stop()
    expect(voice.state.value).toBe('error')
    expect(voice.error.value).toContain('Provider unavailable')
    expect(voice.audio.value?.size).toBeGreaterThan(0)
    expect(onResult).not.toHaveBeenCalled()
    await voice.retry()
    expect(getUserMedia).toHaveBeenCalledOnce()
    expect(transcribeVoice).toHaveBeenCalledTimes(2)
    expect(onResult).toHaveBeenCalledOnce()
  })

  it('names the server reason, not the connection, while a failing speech service is retried', async () => {
    vi.mocked(transcribeVoice).mockRejectedValueOnce(
      new ApiRequestError(502, 'Speech provider could not be reached', 'voice_provider_error'),
    )
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    const stopping = voice.stop()
    await settle()
    expect(voice.state.value).toBe('processing')
    expect(voice.waiting.value).toEqual({
      offline: false,
      message: 'Speech provider could not be reached. Trying again…',
    })
    await vi.advanceTimersByTimeAsync(2_000)
    await stopping
    expect(transcribeVoice).toHaveBeenCalledTimes(2)
    expect(onResult).toHaveBeenCalledOnce()
    expect(voice.waiting.value).toBeNull()
  })

  it.for([
    [true, 'OpenCuria could not be reached. Trying again… The recording is kept.'],
    [false, 'Waiting for connection… The recording is kept.'],
  ] as const)(
    'keeps a recording whose upload failed (browser online: %s) until the network returns',
    async ([onLine, message]) => {
      vi.stubGlobal('navigator', { onLine, mediaDevices: { getUserMedia } })
      vi.mocked(transcribeVoice).mockRejectedValueOnce(new ConnectionError())
      const { voice, onResult } = create()
      await voice.start(options)
      now = 1000
      const stopping = voice.stop()
      await settle()
      expect(voice.state.value).toBe('processing')
      expect(voice.waiting.value).toEqual({ offline: true, message })
      globalThis.dispatchEvent(new Event('online'))
      await stopping
      expect(transcribeVoice).toHaveBeenCalledTimes(2)
      expect(onResult).toHaveBeenCalledOnce()
      expect(voice.waiting.value).toBeNull()
    },
  )

  it('transcribes right away although the browser claims to be offline', async () => {
    vi.stubGlobal('navigator', { onLine: false, mediaDevices: { getUserMedia } })
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    const stopping = voice.stop()
    await settle()
    expect(transcribeVoice).toHaveBeenCalledOnce()
    await stopping
    expect(onResult).toHaveBeenCalledExactlyOnceWith('Clean text.', undefined)
    expect(voice.waiting.value).toBeNull()
  })

  it('does not duplicate paid provider requests when retry is triggered twice', async () => {
    const pending = deferred<VoiceTranscript>()
    vi.mocked(transcribeVoice)
      .mockRejectedValueOnce(new Error('Connection lost'))
      .mockReturnValueOnce(pending.promise)
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    await voice.stop()
    const first = voice.retry()
    const second = voice.retry()
    await settle()
    expect(transcribeVoice).toHaveBeenCalledTimes(2)
    pending.resolve(transcript)
    await Promise.all([first, second])
    expect(onResult).toHaveBeenCalledOnce()
  })

  it('aborts timed-out processing while preserving audio for retry', async () => {
    vi.mocked(transcribeVoice).mockImplementationOnce(
      (_workspace, _payload, signal) =>
        new Promise((_resolve, reject) => {
          present(signal).addEventListener(
            'abort',
            () => {
              reject(new DOMException('Aborted', 'AbortError'))
            },
            { once: true },
          )
        }),
    )
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    const stopping = voice.stop()
    await settle()
    const signal = present(present(vi.mocked(transcribeVoice).mock.calls[0])[2])
    await vi.advanceTimersByTimeAsync(299_999)
    expect(signal.aborted).toBe(false)
    expect(voice.state.value).toBe('processing')
    await vi.advanceTimersByTimeAsync(1)
    await stopping
    expect(signal.aborted).toBe(true)
    expect(voice.state.value).toBe('error')
    expect(voice.error.value).toMatch(/timed out/i)
    expect(voice.audio.value?.size).toBeGreaterThan(0)
    expect(onResult).not.toHaveBeenCalled()
    await voice.retry()
    expect(getUserMedia).toHaveBeenCalledOnce()
    expect(onResult).toHaveBeenCalledOnce()
  })

  it('cleans up if the browser never emits its final recorder stop event', async () => {
    const { voice, onResult } = create()
    await voice.start(options)
    const recorder = present(FakeMediaRecorder.instances[0])
    recorder.emit('unfinished-audio')
    recorder.stop.mockImplementation(() => {
      recorder.state = 'inactive'
    })
    now = 1000
    const stopping = voice.stop()
    await vi.advanceTimersByTimeAsync(10_000)
    await stopping
    expect(voice.state.value).toBe('idle')
    expect(voice.error.value).toMatch(/could not finish/i)
    expect(voice.audio.value).toBeNull()
    expect(media.track.stop).toHaveBeenCalledOnce()
    expect(transcribeVoice).not.toHaveBeenCalled()
    expect(onResult).not.toHaveBeenCalled()
    await voice.start(options)
    expect(voice.state.value).toBe('recording')
  })

  it('preserves dictation after visual failure and only inserts it after an explicit fallback choice', async () => {
    vi.mocked(startPointing).mockReturnValueOnce({
      stop: vi.fn().mockRejectedValue(new Error('Desktop disconnected')),
      cancel: vi.fn(),
      audioActivity: vi.fn(),
    })
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    await voice.stop()
    expect(voice.state.value).toBe('error')
    expect(voice.pointingFailed.value).toBe(true)
    expect(voice.error.value).toContain('Desktop disconnected')
    expect(voice.audio.value).not.toBeNull()
    expect(transcribeVoice).toHaveBeenCalledOnce()
    expect(onResult).not.toHaveBeenCalled()
    await voice.useDictationOnly()
    expect(transcribeVoice).toHaveBeenCalledOnce()
    expect(saveVoiceRecording).not.toHaveBeenCalled()
    expect(onResult).toHaveBeenCalledExactlyOnceWith('Clean text.', undefined)
  })

  it('releases tracks and prevents insertion when the composer unmounts', async () => {
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    present(wrappers[0]).unmount()
    await settle()
    expect(media.track.stop).toHaveBeenCalledOnce()
    expect(onResult).not.toHaveBeenCalled()
    expect(transcribeVoice).not.toHaveBeenCalled()
  })

  it('prevents two composers from competing for the microphone', async () => {
    const first = create()
    const second = create()
    await first.voice.start(options)
    await second.voice.start(options)
    expect(getUserMedia).toHaveBeenCalledOnce()
    expect(second.voice.error.value).toMatch(/already active/i)
    first.voice.cancel()
    await second.voice.start(options)
    expect(second.voice.state.value).toBe('recording')
  })

  it('stops on tab hiding to avoid claiming continuous visual observations', async () => {
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1500
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
    expect(onResult).toHaveBeenCalledOnce()
    expect(media.track.stop).toHaveBeenCalledOnce()
  })

  it('drops oversized audio and releases the microphone', async () => {
    const { voice } = create()
    await voice.start({ ...options, maxAudioBytes: 4 })
    present(FakeMediaRecorder.instances[0]).emit('oversized')
    await settle()
    expect(voice.error.value).toMatch(/size limit/i)
    expect(voice.audio.value).toBeNull()
    expect(media.track.stop).toHaveBeenCalledOnce()
    expect(transcribeVoice).not.toHaveBeenCalled()
  })

  it('does not let a cancelled request seed a later recording with its stale transcript', async () => {
    const pending = deferred<VoiceTranscript>()
    vi.mocked(transcribeVoice).mockReturnValueOnce(pending.promise)
    const { voice, onResult } = create()
    await voice.start(options)
    now = 1000
    const oldStop = voice.stop()
    await settle()
    voice.cancel()
    await voice.start(options)
    pending.resolve({ ...transcript, text: 'Old cancelled words.' })
    await oldStop
    now = 2000
    await voice.stop()
    expect(transcribeVoice).toHaveBeenCalledTimes(2)
    expect(onResult).toHaveBeenCalledExactlyOnceWith('Clean text.', undefined)
  })
})

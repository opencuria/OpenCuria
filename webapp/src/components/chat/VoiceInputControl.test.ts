import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, nextTick, ref } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import VoiceInputControl from './VoiceInputControl.vue'
import VoiceCaptureBar from './VoiceCaptureBar.vue'
import { getVoiceConfig, type VoiceConfig } from '@/services/voice.api'
import { voiceSupported, voiceUnavailableReason } from '@/composables/useVoiceInput'
import { voiceCaptureControls } from '@/lib/voiceCaptureControls'
import { pointingEngaged, pointingError } from '@/services/voicePointing'
import { buildVoiceSettings } from '@opencuria/client/types/voice.fixtures'

let deliverResult: (text: string, path?: string) => void
let voice: ReturnType<typeof makeVoice>
vi.mock('@/services/voice.api', () => ({ getVoiceConfig: vi.fn() }))
vi.mock('@/composables/useVoiceInput', () => ({
  voiceSupported: vi.fn(() => true),
  voiceUnavailableReason: vi.fn(() => ''),
  useVoiceInput: (callback: typeof deliverResult) => {
    deliverResult = callback
    return voice
  },
}))
function makeVoice() {
  const state = ref<'idle' | 'requesting' | 'recording' | 'processing' | 'error'>('idle')
  return {
    state,
    error: ref(''),
    warning: ref(''),
    audioLevels: ref<number[]>([]),
    pointingFailed: ref(false),
    waiting: ref(false),
    busy: computed(() => state.value !== 'idle'),
    start: vi.fn(async () => {
      state.value = 'recording'
    }),
    stop: vi.fn(async () => {
      state.value = 'processing'
    }),
    retry: vi.fn(async () => {}),
    useDictationOnly: vi.fn(async () => {}),
    cancel: vi.fn(() => {
      state.value = 'idle'
    }),
  }
}
const config: VoiceConfig = buildVoiceSettings({
  default_model: 'openrouter/saved-speech',
  cleanup_model: 'openrouter/cleanup-model',
  models: [{ id: 'openrouter/saved-speech', name: 'Saved speech' }],
  max_duration_ms: 300_000,
  max_audio_bytes: 1_500_000,
})
let wrappers: VueWrapper[] = []
function create(
  props: { workspaceId: string; contextKey?: string; disabled?: boolean } = {
    workspaceId: 'workspace-1',
  },
) {
  const wrapper = mount(VoiceInputControl, { props, attachTo: document.body })
  wrappers.push(wrapper)
  return wrapper
}
function namedButton(text: string) {
  const result = Array.from(document.body.querySelectorAll<HTMLButtonElement>('button')).find(
    (button) => button.textContent?.includes(text),
  )
  expect(result, `button ${text}`).toBeDefined()
  return result!
}
async function record(wrapper: VueWrapper) {
  await wrapper.get('[data-testid="composer-voice"]').trigger('click')
  await flushPromises()
}
beforeEach(() => {
  vi.clearAllMocks()
  voice = makeVoice()
  voiceCaptureControls.value = null
  vi.mocked(voiceSupported).mockReturnValue(true)
  vi.mocked(voiceUnavailableReason).mockReturnValue('')
  vi.mocked(getVoiceConfig).mockResolvedValue(config)
})
afterEach(() => {
  wrappers.forEach((wrapper) => wrapper.unmount())
  wrappers = []
  voiceCaptureControls.value = null
  pointingEngaged.value = false
  pointingError.value = null
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

describe('VoiceInputControl', () => {
  it('stops into the composer for editing and refreshes saved limits for the next recording', async () => {
    const wrapper = create()
    await record(wrapper)
    await wrapper.get('[data-testid="voice-stop"]').trigger('click')
    expect(voice.stop).toHaveBeenCalledOnce()
    deliverResult('Edit me.')
    expect(wrapper.emitted('result')).toEqual([['Edit me.', undefined, false]])
    voice.state.value = 'idle'
    vi.mocked(getVoiceConfig).mockResolvedValueOnce({ ...config, max_duration_ms: 30_000 })
    await nextTick()
    await record(wrapper)
    expect(voice.start).toHaveBeenLastCalledWith(expect.objectContaining({ maxDurationMs: 30_000 }))
  })

  it('asks the composer to send once transcription finishes, including after a retry', async () => {
    const wrapper = create()
    await record(wrapper)
    await wrapper.get('[data-testid="voice-send"]').trigger('click')
    expect(voice.stop).toHaveBeenCalledOnce()
    voice.error.value = 'Provider unavailable'
    voice.state.value = 'error'
    await nextTick()
    namedButton('Retry').click()
    expect(voice.retry).toHaveBeenCalledOnce()
    deliverResult('Ship it.', '/workspace/.opencuria/recordings/id/metadata.json')
    expect(wrapper.emitted('result')).toEqual([
      ['Ship it.', '/workspace/.opencuria/recordings/id/metadata.json', true],
    ])
    // The send choice is consumed; a later plain stop must not send.
    deliverResult('Later.')
    expect(wrapper.emitted('result')?.[1]).toEqual(['Later.', undefined, false])
  })

  it('reports a settings load failure and allows the next microphone click to retry', async () => {
    vi.mocked(getVoiceConfig).mockRejectedValueOnce(new Error('Connection unavailable'))
    const wrapper = create()
    await record(wrapper)
    expect(wrapper.get('[role="alert"]').text()).toContain('Connection unavailable')
    expect(voice.start).not.toHaveBeenCalled()
    await record(wrapper)
    expect(voice.start).toHaveBeenCalledOnce()
  })

  it('cancels pending settings and ignores a response after navigating to another chat', async () => {
    let resolve!: (result: VoiceConfig) => void
    vi.mocked(getVoiceConfig).mockReturnValueOnce(
      new Promise((res) => {
        resolve = res
      }),
    )
    const wrapper = create({ workspaceId: 'workspace-1', contextKey: 'chat-1' })
    await wrapper.get('[data-testid="composer-voice"]').trigger('click')
    const signal = vi.mocked(getVoiceConfig).mock.calls[0]![1]!
    await wrapper.setProps({ workspaceId: 'workspace-2', contextKey: 'chat-2' })
    expect(signal.aborted).toBe(true)
    resolve(config)
    await flushPromises()
    expect(voice.start).not.toHaveBeenCalled()
    await record(wrapper)
    expect(voice.start).toHaveBeenCalledWith(
      expect.objectContaining({ workspaceId: 'workspace-2' }),
    )
  })

  it('cancels recording when the composer becomes disabled', async () => {
    const wrapper = create()
    await record(wrapper)
    await wrapper.setProps({ disabled: true })
    expect(voice.cancel).toHaveBeenCalledOnce()
    expect(voiceCaptureControls.value).toBeNull()
    expect(wrapper.get<HTMLButtonElement>('[data-testid="composer-voice"]').element.disabled).toBe(
      true,
    )
  })

  it('preserves retry and discard controls after processing errors', async () => {
    const wrapper = create()
    voice.error.value = 'Provider unavailable'
    voice.state.value = 'error'
    await nextTick()
    namedButton('Retry').click()
    expect(voice.retry).toHaveBeenCalledOnce()
    namedButton('Discard').click()
    await nextTick()
    expect(voice.cancel).toHaveBeenCalledOnce()
    expect(wrapper.emitted('busy')?.slice(-1)[0]).toEqual([false])
  })
})

describe('VoiceCaptureBar', () => {
  const resizeCallbacks = new Map<Element, (width: number) => void>()
  beforeEach(() => {
    resizeCallbacks.clear()
    class FakeResizeObserver {
      private targets = new Set<Element>()
      constructor(private callback: ResizeObserverCallback) {}
      observe(target: Element): void {
        this.targets.add(target)
        resizeCallbacks.set(target, (width) =>
          this.callback(
            [{ target, contentRect: { width } } as ResizeObserverEntry],
            this as unknown as ResizeObserver,
          ),
        )
      }
      disconnect(): void {
        this.targets.forEach((target) => resizeCallbacks.delete(target))
        this.targets.clear()
      }
    }
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  })
  function controls(overrides: Partial<NonNullable<typeof voiceCaptureControls.value>> = {}) {
    return {
      workspaceId: 'workspace-1',
      state: 'recording' as const,
      levels: [0, 0.5, 1],
      stop: vi.fn(),
      send: vi.fn(),
      cancel: vi.fn(),
      ...overrides,
    }
  }

  it('keeps cancellation available during permissions, transcription and errors', async () => {
    voiceCaptureControls.value = controls({ state: 'requesting' })
    const wrapper = mount(VoiceCaptureBar)
    wrappers.push(wrapper)
    expect(wrapper.text()).toContain('Waiting for microphone')
    expect(wrapper.get<HTMLButtonElement>('[aria-label="Stop and send"]').element.disabled).toBe(
      true,
    )
    voiceCaptureControls.value = controls({ state: 'processing' })
    await nextTick()
    expect(wrapper.text()).toContain('Transcribing')
    expect(wrapper.get<HTMLButtonElement>('[aria-label="Stop and edit"]').element.disabled).toBe(
      true,
    )
    expect(wrapper.find('[aria-label="Discard recording"]').exists()).toBe(true)
    voiceCaptureControls.value = controls({ state: 'processing', waiting: true })
    await nextTick()
    expect(wrapper.get('[data-testid="voice-waiting"]').text()).toMatch(/Waiting for connection/)
    expect(wrapper.find('[aria-label="Discard recording"]').exists()).toBe(true)
    voiceCaptureControls.value = controls({ state: 'error' })
    await nextTick()
    expect(wrapper.text()).toContain('Review it in the composer')
    expect(wrapper.find('[aria-label="Stop and send"]').exists()).toBe(false)
    expect(wrapper.find('[aria-label="Discard recording"]').exists()).toBe(true)
  })
})

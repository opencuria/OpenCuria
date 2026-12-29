import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { mount, type VueWrapper } from '@vue/test-utils'

import VoiceCaptureBar from './VoiceCaptureBar.vue'
import { voiceCaptureControls } from '@/lib/voiceCaptureControls'
import { pointingEngaged, pointingError } from '@/services/voicePointing'
import { FakeResizeObserver } from '@/components/observers.fixtures'

let wrappers: VueWrapper[] = []

/** Reports an 18 px wide waveform: room for four 3 px bars with 3 px gaps. */
class WaveformWidthObserver extends FakeResizeObserver {
  constructor(private readonly callback: ResizeObserverCallback) {
    super()
  }

  override observe(target: Element): void {
    super.observe(target)
    const size = [{ inlineSize: 18, blockSize: 32 }]
    const entry: ResizeObserverEntry = {
      target,
      contentRect: new DOMRectReadOnly(0, 0, 18, 32),
      contentBoxSize: size,
      borderBoxSize: size,
      devicePixelContentBoxSize: size,
    }
    this.callback([entry], this)
  }
}

function mountBar(embedded = false) {
  const wrapper = mount(VoiceCaptureBar, { props: { embedded } })
  wrappers.push(wrapper)
  return wrapper
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
})

afterEach(() => {
  for (const wrapper of wrappers) wrapper.unmount()
  wrappers = []
  voiceCaptureControls.value = null
  pointingEngaged.value = false
  pointingError.value = null
  vi.unstubAllGlobals()
})

describe('VoiceCaptureBar', () => {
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
    const wrapper = mountBar()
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
    const offline = 'Waiting for connection… The recording is kept.'
    voiceCaptureControls.value = controls({
      state: 'processing',
      waiting: { offline: true, message: offline },
    })
    await nextTick()
    expect(wrapper.get('[data-testid="voice-waiting"]').text()).toBe(offline)
    expect(wrapper.get('[data-testid="voice-waiting"]').attributes('title')).toBe(offline)
    expect(wrapper.find('[aria-label="Discard recording"]').exists()).toBe(true)
    voiceCaptureControls.value = controls({ state: 'error' })
    await nextTick()
    expect(wrapper.text()).toContain('Review it in the composer')
    expect(wrapper.find('[aria-label="Stop and send"]').exists()).toBe(false)
    expect(wrapper.find('[aria-label="Discard recording"]').exists()).toBe(true)
  })

  it('shows why a reachable server is retried instead of blaming the connection', () => {
    voiceCaptureControls.value = controls({
      state: 'processing',
      waiting: { offline: false, message: 'Speech provider could not be reached. Trying again…' },
    })
    const wrapper = mountBar(true)
    const waiting = wrapper.get('[data-testid="voice-waiting"]')
    expect(waiting.text()).toBe('Speech provider could not be reached. Trying again…')
    expect(waiting.text()).not.toContain('connection')
    expect(waiting.find('svg.lucide-cloud-off').exists()).toBe(false)
    expect(waiting.find('svg.lucide-rotate-ccw').exists()).toBe(true)
  })

  it('draws the newest microphone levels and wires the three actions', async () => {
    vi.stubGlobal('ResizeObserver', WaveformWidthObserver)
    const current = controls({ levels: [0, 1] })
    voiceCaptureControls.value = current
    const wrapper = mountBar()
    await nextTick()
    expect(wrapper.text()).toContain('Recording')
    const heights = wrapper
      .findAll('[data-testid="voice-waveform"] span')
      .map((bar) => (bar.element as HTMLElement).style.height)
    expect(heights).toEqual(['28px', '3px', '3px', '3px'])
    await wrapper.get('[data-testid="voice-stop"]').trigger('click')
    await wrapper.get('[data-testid="voice-send"]').trigger('click')
    await wrapper.get('[data-testid="voice-cancel"]').trigger('click')
    expect(current.stop).toHaveBeenCalledOnce()
    expect(current.send).toHaveBeenCalledOnce()
    expect(current.cancel).toHaveBeenCalledOnce()
  })

  it('shows pointing state only while recording', async () => {
    voiceCaptureControls.value = controls()
    pointingEngaged.value = true
    const wrapper = mountBar()
    expect(wrapper.find('[aria-label="Pointing is recorded"]').exists()).toBe(true)
    pointingError.value = 'Desktop gone'
    await nextTick()
    expect(wrapper.text()).toContain('Pointing failed')
    expect(wrapper.find('[aria-label="Pointing is recorded"]').exists()).toBe(false)
    voiceCaptureControls.value = controls({ state: 'processing' })
    await nextTick()
    expect(wrapper.text()).not.toContain('Pointing failed')
  })

  it('renders nothing without a recording and keeps embedded errors short', async () => {
    const wrapper = mountBar(true)
    expect(wrapper.find('[data-testid="voice-capture-bar"]').exists()).toBe(false)
    voiceCaptureControls.value = controls({ state: 'error' })
    await nextTick()
    expect(wrapper.text()).toContain('Voice input needs attention.')
    expect(wrapper.text()).not.toContain('Review it in the composer')
  })
})

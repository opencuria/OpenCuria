import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { VOICE_MAX_DURATION_MS, VOICE_MAX_POINTERS } from '@opencuria/chat-core/voiceInput'
import {
  activePointingWorkspace,
  pointingEngaged,
  pointingError,
  registerPointingDesktop,
  startPointing,
} from './voicePointing'
import { present } from '@/components/queries.fixtures'
import { frameReply, frameRequests, viewer } from './desktopViewer.fixtures'

const transport = vi.hoisted(() => ({
  upload: vi.fn<
    (
      workspaceId: string,
      input: { directory: string; filename: string; body: Blob; signal?: AbortSignal },
    ) => Promise<{ path: string; size: number }>
  >(() => Promise.resolve({ path: '', size: 0 })),
}))
vi.mock('@/services/workspaceFiles', () => ({
  workspaceFiles: () => ({ upload: transport.upload }),
}))

const recordingId = '11111111-1111-4111-8111-111111111111'
let recording: ReturnType<typeof startPointing> | null = null
let unregister: (() => void) | null = null
let hit: Element | null = null

function move(type: string, x = 200, y = 100): void {
  document.dispatchEvent(new MouseEvent(type, { clientX: x, clientY: y, bubbles: true }))
}

/** A 1000x500 workspace image rendered at 400x200 from (100, 50). */
function markedImage(): HTMLImageElement {
  const image = document.createElement('img')
  image.dataset['voiceImagePath'] = '/workspace/design.png'
  image.dataset['voiceWorkspace'] = 'workspace-a'
  Object.defineProperties(image, { naturalWidth: { value: 1000 }, naturalHeight: { value: 500 } })
  image.getBoundingClientRect = () => ({ left: 100, top: 50, width: 400, height: 200 }) as DOMRect
  return image
}

function pointAt(iframe: HTMLIFrameElement, overrides = {}): void {
  window.dispatchEvent(
    new MessageEvent('message', {
      origin: 'https://desktop.test',
      source: iframe.contentWindow,
      data: {
        type: 'opencuria:voice-pointer',
        sessionId: recordingId,
        event: 'move',
        observed_at: performance.timeOrigin + performance.now(),
        width: 1920,
        height: 1080,
        x: 960,
        y: 540,
        ...overrides,
      },
    }),
  )
}

describe('voice pointing', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => hit })
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    hit = null
  })

  afterEach(() => {
    recording?.cancel()
    recording = null
    unregister?.()
    unregister = null
    document.body.innerHTML = ''
    activePointingWorkspace.value = null
    pointingEngaged.value = false
    pointingError.value = null
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('samples a marked workspace image, clicks and explicit leaving on the shared clock', async () => {
    const image = markedImage()
    hit = image
    recording = startPointing('workspace-a', recordingId, performance.now())
    move('pointermove')
    await vi.advanceTimersByTimeAsync(100)
    move('pointerdown')
    move('pointerup')
    window.dispatchEvent(new Event('blur'))
    expect(pointingEngaged.value).toBe(true)
    const result = present(await recording.stop())
    expect(result.pointers[0]).toEqual({
      t_ms: 100,
      event: 'move',
      x: 250,
      y: 125,
      target: { kind: 'image', path: '/workspace/design.png', width: 1000, height: 500 },
    })
    expect(result.pointers.map((point) => point.event)).toEqual(['move', 'down', 'up', 'leave'])
    expect(result.pointers[result.pointers.length - 1]?.target).toBeNull()
    expect(activePointingWorkspace.value).toBeNull()
    expect(transport.upload).not.toHaveBeenCalled()
  })

  it('never logs browser URLs, escaped paths or images from another workspace', async () => {
    const image = document.createElement('img')
    image.dataset['voiceImagePath'] = '/workspace/../secret.png'
    image.dataset['voiceWorkspace'] = 'workspace-a'
    hit = image
    recording = startPointing('workspace-a', recordingId, performance.now())
    move('pointermove')
    await vi.advanceTimersByTimeAsync(100)
    image.dataset['voiceImagePath'] = 'blob:https://example.test/secret'
    await vi.advanceTimersByTimeAsync(100)
    image.dataset['voiceImagePath'] = '/workspace/design.png'
    image.dataset['voiceWorkspace'] = 'workspace-b'
    await vi.advanceTimersByTimeAsync(100)
    expect(pointingEngaged.value).toBe(false)
    // Nothing recordable was pointed at, so the dictation stays plain.
    expect(await recording.stop()).toBeNull()
  })

  it('stays passive for plain dictation: no frames, no uploads and no result', async () => {
    const { iframe, send } = viewer()
    unregister = registerPointingDesktop('workspace-a', () => iframe)
    recording = startPointing('workspace-a', recordingId, performance.now())
    move('pointermove')
    await vi.advanceTimersByTimeAsync(2000)
    expect(frameRequests(send)).toHaveLength(0)
    // The viewer is still observed so pointing can start at any moment.
    expect(send).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'opencuria:voice-observe', enabled: true, frameWidth: 0 }),
      'https://desktop.test',
    )
    expect(await recording.stop()).toBeNull()
    expect(transport.upload).not.toHaveBeenCalled()
    expect(pointingEngaged.value).toBe(false)
  })

  it('rejects concurrent recordings and cancels all listeners and timers', async () => {
    recording = startPointing('workspace-a', recordingId, performance.now())
    expect(() => startPointing('workspace-b', recordingId, performance.now())).toThrow(
      'already active',
    )
    recording.cancel()
    move('pointerdown')
    await vi.advanceTimersByTimeAsync(1000)
    await expect(recording.stop()).rejects.toThrow('cancelled')
    expect(transport.upload).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('ignores a frame observed after stop and never uploads it', async () => {
    const { iframe, send } = viewer()
    unregister = registerPointingDesktop('workspace-a', () => iframe)
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    pointAt(iframe)
    const result = recording.stop()
    frameReply(iframe, present(frameRequests(send)[0]).requestId)
    expect(await result).toBeNull()
    expect(transport.upload).not.toHaveBeenCalled()
  })

  it('bounds click floods and reports an explicit failure instead of growing indefinitely', async () => {
    const image = markedImage()
    hit = image
    recording = startPointing('workspace-a', recordingId, performance.now())
    for (let index = 0; index <= VOICE_MAX_POINTERS; index++) move('pointerdown')
    expect(pointingError.value).toContain('event limit')
    await expect(recording.stop()).rejects.toThrow('event limit')
    expect(activePointingWorkspace.value).toBeNull()
  })

  it('never attaches pointer coordinates to a frame with different natural dimensions', async () => {
    const { iframe, send } = viewer()
    unregister = registerPointingDesktop('workspace-a', () => iframe)
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    pointAt(iframe)
    frameReply(iframe, present(frameRequests(send)[0]).requestId)
    await vi.advanceTimersByTimeAsync(100)
    window.dispatchEvent(
      new MessageEvent('message', {
        source: iframe.contentWindow,
        origin: 'https://desktop.test',
        data: {
          type: 'opencuria:voice-pointer',
          sessionId: recordingId,
          event: 'down',
          observed_at: performance.timeOrigin + performance.now(),
          width: 700,
          height: 230,
          x: 350,
          y: 115,
        },
      }),
    )
    const result = present(await recording.stop())
    expect(result.frames).toHaveLength(1)
    expect(result.pointers.find((point) => point.event === 'down')?.target).toBeNull()
  })

  // Ten minutes at the recorder's limits: a pointer move per 100 ms sample
  // (the recorder drops samples that did not move, so fewer moves would leave
  // the pointer cap unchecked), a click per second and 1,200 captures. jsdom
  // checks each of the 8,400 viewer messages' origin with a URL parse and
  // computes each capture's style in JavaScript: 2.5-3 s of CPU on an idle
  // machine, so the default 5 s budget fails under load.
  it('records ten minutes of changing desktop content, movement and clicks within the limits', async () => {
    const { iframe, send } = viewer()
    send.mockImplementation((data) => {
      if (data.type !== 'opencuria:voice-frame') return
      // Account for 200 KiB JPEGs without allocating 240 MiB in this unit test.
      const blob = new Blob(['jpeg'], { type: 'image/jpeg' })
      Object.defineProperty(blob, 'size', { value: 200 * 1024 })
      queueMicrotask(() => {
        frameReply(iframe, data.requestId, {
          data: {
            type: data.type,
            requestId: data.requestId,
            frameId: data.requestId,
            blob,
            width: 1920,
            height: 1080,
            captured_at: performance.timeOrigin + performance.now(),
          },
        })
      })
    })
    unregister = registerPointingDesktop('workspace-a', () => iframe)
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    pointAt(iframe)
    const activity = setInterval(() => {
      const x = Math.floor(performance.now() / 100) % 1920
      pointAt(iframe, { x })
      if (performance.now() % 1000 === 0) {
        pointAt(iframe, { event: 'down', x })
        pointAt(iframe, { event: 'up', x })
      }
      present(recording).audioActivity()
    }, 100)
    await vi.advanceTimersByTimeAsync(VOICE_MAX_DURATION_MS)
    clearInterval(activity)
    expect(pointingError.value).toBeNull()
    const result = present(await recording.stop())
    expect(result.frames).toHaveLength(1201)
    const lastFrame = present(result.frames[result.frames.length - 1])
    expect(lastFrame.t_ms).toBe(VOICE_MAX_DURATION_MS)
    expect(result.pointers.length).toBeGreaterThan(6000)
    expect(result.pointers.length).toBeLessThan(VOICE_MAX_POINTERS)
    const clicks = result.pointers.filter((point) => point.event === 'down')
    const lastClick = present(clicks[clicks.length - 1])
    expect(lastClick.t_ms).toBe(VOICE_MAX_DURATION_MS)
    expect(lastClick.target?.kind).toBe('desktop')
    expect(lastClick.target?.path).toBe(lastFrame.path)
    expect(transport.upload).toHaveBeenCalledTimes(1201)
    expect(vi.getTimerCount()).toBe(0)
  }, 30_000)

  it('aborts an in-flight capture on stop without corrupting the accepted recording', async () => {
    const { iframe, send } = viewer()
    unregister = registerPointingDesktop('workspace-a', () => iframe)
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    pointAt(iframe)
    frameReply(iframe, present(frameRequests(send)[0]).requestId)
    await vi.advanceTimersByTimeAsync(500)
    expect(frameRequests(send)).toHaveLength(2)
    const result = present(await recording.stop())
    // A late encoder callback from the disabled observer must have no effect.
    frameReply(iframe, present(frameRequests(send)[1]).requestId, { data: {} })
    expect(result.frames).toHaveLength(1)
    expect(pointingError.value).toBeNull()
    expect(transport.upload).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('keeps frame uploads running on stop and aborts them on cancel', async () => {
    const { iframe, send } = viewer()
    transport.upload.mockImplementationOnce(() => new Promise(() => undefined))
    unregister = registerPointingDesktop('workspace-a', () => iframe)
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    pointAt(iframe)
    frameReply(iframe, present(frameRequests(send)[0]).requestId)
    await vi.advanceTimersByTimeAsync(100)
    const signal = present(present(transport.upload.mock.calls[0])[1].signal)
    void recording.stop()
    expect(signal.aborted).toBe(false)
    recording.cancel()
    recording = null
    expect(signal.aborted).toBe(true)
  })
})

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { VOICE_MAX_DURATION_MS, VOICE_MAX_POINTERS } from '@opencuria/chat-core/voiceInput'
import {
  activePointingWorkspace,
  pointingError,
  registerPointingPreview,
  startPointing,
} from './voicePointing'
import { present } from '@/components/queries.fixtures'

vi.mock('@/services/workspaceFiles', () => ({ workspaceFiles: () => ({ upload: vi.fn() }) }))

const ORIGIN = 'https://k3x7.preview.test'
const recordingId = '22222222-2222-4222-8222-222222222222'
let recording: ReturnType<typeof startPointing> | null = null
let unregister: (() => void) | null = null

/** A shown preview iframe whose window records what the web app posts. */
function previewFrame(accepts?: (origin: string) => boolean) {
  const iframe = document.createElement('iframe')
  document.body.append(iframe)
  iframe.getBoundingClientRect = () => ({ left: 0, top: 0, width: 800, height: 600 }) as DOMRect
  const posted: unknown[] = []
  vi.spyOn(present(iframe.contentWindow), 'postMessage').mockImplementation((data) => {
    posted.push(data)
  })
  unregister = registerPointingPreview('workspace-a', () => ({
    iframe,
    origin: ORIGIN,
    ...(accepts ? { accepts } : {}),
    context: { name: 'web', url: `${ORIGIN}/` },
  }))
  return { iframe, posted }
}

/** A message of the preview's bridge, timed on the shared clock. */
function report(iframe: HTMLIFrameElement, data: Record<string, unknown>, origin = ORIGIN) {
  const at = performance.timeOrigin + performance.now()
  window.dispatchEvent(
    new MessageEvent('message', {
      origin,
      source: iframe.contentWindow,
      data: { sessionId: recordingId, observed_at: at, ...data },
    }),
  )
}

const add = { role: 'button', text: 'Add', test_id: 'add', selector: '[data-testid="add"]' }

/** What the web app asks the bridge: to report, with the red laser as its mouse. */
function observation(enabled: boolean) {
  const cursor = expect.stringMatching(
    /^url\("data:image\/svg\+xml,.*ff2424.*"\) 12 12, crosshair$/,
  )
  return { type: 'opencuria:preview-observe', sessionId: recordingId, enabled, cursor }
}

describe('voice pointing on a web preview', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => null })
  })

  afterEach(() => {
    recording?.cancel()
    recording = null
    unregister?.()
    unregister = null
    document.body.innerHTML = ''
    activePointingWorkspace.value = null
    vi.useRealTimers()
  })

  it('records pages, pointer, clicks with their element, logs and requests', async () => {
    const { iframe, posted } = previewFrame()
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    expect(posted).toEqual([observation(true)])
    report(iframe, {
      type: 'opencuria:preview-page',
      url: '/todos',
      title: 'Todos',
      texts: ['Add'],
    })
    await vi.advanceTimersByTimeAsync(100)
    report(iframe, {
      type: 'opencuria:preview-pointer',
      event: 'move',
      url: '/todos',
      x: 40,
      y: 50,
      width: 800,
      height: 600,
      element: add,
    })
    await vi.advanceTimersByTimeAsync(100)
    report(iframe, {
      type: 'opencuria:preview-pointer',
      event: 'down',
      url: '/todos',
      x: 41,
      y: 50,
      width: 800,
      height: 600,
      element: add,
    })
    report(iframe, {
      type: 'opencuria:preview-event',
      event: {
        kind: 'network',
        method: 'post',
        url: '/api/todos?token=x',
        status: 201,
        t: performance.timeOrigin + performance.now(),
      },
    })
    // Foreign windows and other recordings are not heard.
    report(
      iframe,
      { type: 'opencuria:preview-event', event: { kind: 'log', message: 'x' } },
      'https://evil.test',
    )
    report(iframe, { type: 'opencuria:preview-page', url: '/other', sessionId: 'other' })
    report(iframe, {
      type: 'opencuria:preview-pointer',
      event: 'down',
      url: '//evil',
      x: 1,
      y: 1,
      width: 8,
      height: 8,
    })
    const result = present(await recording.stop())
    expect(result.preview).toEqual({ name: 'web', url: `${ORIGIN}/` })
    expect(result.events).toEqual([
      { t_ms: 0, kind: 'page', url: '/todos', message: 'Todos', texts: ['Add'] },
      { t_ms: 200, kind: 'network', method: 'POST', url: '/api/todos?token=…', status: 201 },
    ])
    const target = { kind: 'page', path: '/todos', width: 800, height: 600 }
    expect(result.pointers.filter((point) => point.event === 'down')).toEqual([
      { t_ms: 200, event: 'down', x: 41, y: 50, target, element: add },
    ])
    expect(
      result.pointers.some((point) => point.event === 'move' && point.target?.kind === 'page'),
    ).toBe(true)
    expect(posted[posted.length - 1]).toEqual(observation(false))
  })

  it('ends the laser on the preview when the recording fails', async () => {
    const { iframe, posted } = previewFrame()
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    const press = { type: 'opencuria:preview-pointer', event: 'down', url: '/', x: 1, y: 1 }
    for (let count = 0; count <= VOICE_MAX_POINTERS; count++)
      report(iframe, { ...press, width: 800, height: 600 })
    expect(pointingError.value).toContain('event limit')
    expect(posted[posted.length - 1]).toEqual(observation(false))
    const asked = posted.length
    await vi.advanceTimersByTimeAsync(2000)
    expect(posted).toHaveLength(asked)
  })

  it('ends the laser on the preview once the longest recording is over', async () => {
    const { posted } = previewFrame()
    recording = startPointing('workspace-a', recordingId, performance.now() - VOICE_MAX_DURATION_MS)
    await vi.advanceTimersByTimeAsync(0)
    expect(posted).toEqual([observation(true)])
    await vi.advanceTimersByTimeAsync(100)
    expect(posted[posted.length - 1]).toEqual(observation(false))
  })

  it('attaches nothing when nobody pointed at the preview', async () => {
    const { iframe } = previewFrame()
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    report(iframe, {
      type: 'opencuria:preview-event',
      event: { kind: 'log', message: 'idle', t: performance.timeOrigin + performance.now() },
    })
    expect(await recording.stop()).toBeNull()
  })

  it('hears the port views of the preview it accepts', async () => {
    const view = 'https://k3x7-8000.preview.test'
    const { iframe } = previewFrame((origin) => origin === view)
    recording = startPointing('workspace-a', recordingId, performance.now())
    await vi.advanceTimersByTimeAsync(0)
    report(iframe, { type: 'opencuria:preview-page', url: '/admin/', title: 'Admin' }, view)
    report(iframe, { type: 'opencuria:preview-page', url: '/x', title: 'X' }, 'https://evil.test')
    await vi.advanceTimersByTimeAsync(100)
    report(
      iframe,
      {
        type: 'opencuria:preview-pointer',
        event: 'down',
        url: '/admin/',
        x: 5,
        y: 5,
        width: 800,
        height: 600,
        element: add,
      },
      view,
    )
    const result = present(await recording.stop())
    expect(result.events).toEqual([{ t_ms: 0, kind: 'page', url: '/admin/', message: 'Admin' }])
  })
})

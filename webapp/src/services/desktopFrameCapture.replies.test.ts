import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { VISUAL_MAX_FRAME_BYTES } from '@opencuria/chat-core/visualRecording'
import { captureDesktopFrame, validDimension } from './desktopFrameCapture'
import { present } from '@/components/queries.fixtures'
import { frameRequests, viewer } from './desktopViewer.fixtures'

const JPEG = (size = 4): Blob => new Blob([new Uint8Array(size)], { type: 'image/jpeg' })

/** Reply to the first request with `fields` over a valid 1920x1080 frame. */
function reply(iframe: HTMLIFrameElement, requestId: string, fields: object): void {
  window.dispatchEvent(
    new MessageEvent('message', {
      origin: 'https://desktop.test',
      source: iframe.contentWindow,
      data: {
        type: 'opencuria:voice-frame',
        requestId,
        frameId: 'frame-1',
        blob: JPEG(),
        width: 1920,
        height: 1080,
        captured_at: 1000,
        ...fields,
      },
    }),
  )
}

async function capture(fields: object, previousFrameId?: string): Promise<unknown> {
  const { iframe, send } = viewer()
  const promise = captureDesktopFrame(iframe, new AbortController().signal, previousFrameId)
  reply(iframe, present(frameRequests(send)[0]).requestId, fields)
  return promise
}

describe('desktop frame replies', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    document.body.innerHTML = ''
    vi.useRealTimers()
  })

  it.each([
    [{ captured_at: undefined }],
    [{ captured_at: '1000' }],
    [{ captured_at: Number.NaN }],
    [{ captured_at: Number.POSITIVE_INFINITY }],
    [{ frameId: '' }],
    [{ frameId: 'f'.repeat(81) }],
    [{ frameId: 7 }],
    [{ blob: 'jpeg' }],
    [{ blob: new Blob(['png'], { type: 'image/png' }) }],
    [{ blob: JPEG(0) }],
    [{ blob: JPEG(VISUAL_MAX_FRAME_BYTES + 1) }],
    [{ width: 0 }],
    [{ height: 0 }],
    [{ height: 32769 }],
    [{ width: 1.5 }],
    [{ unchanged: 'true', frameId: undefined }],
  ])('refuses a reply with %j', async (fields) => {
    await expect(capture(fields)).rejects.toThrow(/^The desktop frame could not be captured\.$/)
  })

  it('accepts the bounds of every field', async () => {
    const blob = JPEG(VISUAL_MAX_FRAME_BYTES)
    const frameId = 'f'.repeat(80)

    expect(await capture({ frameId, blob, width: 1, height: 32768 })).toEqual({
      frameId,
      blob,
      width: 1,
      height: 32768,
      capturedAt: 1000,
    })
    expect(await capture({ unchanged: true }, 'frame-0')).toEqual({
      unchanged: true,
      capturedAt: 1000,
    })
  })

  it('names valid frame dimensions', () => {
    expect([1, 32768, 0, 32769, 2.5, '9'].map(validDimension)).toEqual([
      true,
      true,
      false,
      false,
      false,
      false,
    ])
  })

  it('ignores messages that are no frame reply of this viewer', async () => {
    const { iframe, send } = viewer()
    const promise = captureDesktopFrame(iframe, new AbortController().signal)
    const requestId = present(frameRequests(send)[0]).requestId
    for (const data of [null, 'frame', { type: 'other', requestId }]) {
      window.dispatchEvent(
        new MessageEvent('message', {
          origin: 'https://desktop.test',
          source: iframe.contentWindow,
          data,
        }),
      )
    }
    reply(iframe, requestId, {})
    expect(await promise).toMatchObject({ frameId: 'frame-1' })
  })

  it('removes its listeners once settled', async () => {
    const { iframe, send } = viewer()
    const abort = new AbortController()
    const removeWindow = vi.spyOn(window, 'removeEventListener')
    const removeSignal = vi.spyOn(abort.signal, 'removeEventListener')
    const promise = captureDesktopFrame(iframe, abort.signal)
    reply(iframe, present(frameRequests(send)[0]).requestId, {})
    await promise

    expect(removeWindow).toHaveBeenCalledWith('message', expect.any(Function))
    expect(removeSignal).toHaveBeenCalledWith('abort', expect.any(Function))
  })

  it('sends nothing when the capture was cancelled before it started', async () => {
    const { iframe, send } = viewer()
    const abort = new AbortController()
    abort.abort()

    await expect(captureDesktopFrame(iframe, abort.signal)).rejects.toThrow(
      /^Desktop capture cancelled\.$/,
    )
    expect(send).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('fails when the viewer window is gone or refuses the request', async () => {
    const iframe = document.createElement('iframe')
    iframe.src = 'https://desktop.test/viewer'
    Object.defineProperty(iframe, 'contentWindow', { value: null })
    await expect(captureDesktopFrame(iframe, new AbortController().signal)).rejects.toThrow(
      /^Desktop viewer is unavailable\.$/,
    )
    const refusing = viewer()
    refusing.send.mockImplementation(() => {
      throw new Error('blocked')
    })
    await expect(
      captureDesktopFrame(refusing.iframe, new AbortController().signal),
    ).rejects.toThrow(/^Desktop viewer is unavailable\.$/)
    expect(vi.getTimerCount()).toBe(0)
  })
})

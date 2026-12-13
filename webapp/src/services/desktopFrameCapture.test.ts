import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { captureDesktopFrame } from './desktopFrameCapture'
import { present } from '@/components/queries.fixtures'
import { frameReply, frameRequests, viewer } from './desktopViewer.fixtures'

describe('desktop frame capture', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    document.body.innerHTML = ''
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('accepts capture replies only from the exact viewer, origin and request', async () => {
    const { iframe, send } = viewer()
    const abort = new AbortController()
    const promise = captureDesktopFrame(iframe, abort.signal)
    const requestId = present(send.mock.calls[0])[0].requestId as string
    let settled = false
    void promise.then(() => {
      settled = true
    })
    frameReply(iframe, requestId, { origin: 'https://evil.test' })
    frameReply(iframe, 'wrong-request')
    frameReply(iframe, requestId, { source: window })
    await Promise.resolve()
    expect(settled).toBe(false)
    frameReply(iframe, requestId)
    expect(await promise).toMatchObject({ blob: expect.any(Blob), frameId: requestId })
    expect(vi.getTimerCount()).toBe(0)
  })

  it('times out frame capture and clears its listener on abort', async () => {
    const { iframe } = viewer()
    const abort = new AbortController()
    const timedOut = expect(captureDesktopFrame(iframe, abort.signal)).rejects.toThrow('timed out')
    await vi.advanceTimersByTimeAsync(5000)
    await timedOut
    const cancelled = expect(captureDesktopFrame(iframe, abort.signal)).rejects.toThrow('cancelled')
    abort.abort()
    await cancelled
    expect(vi.getTimerCount()).toBe(0)
  })

  it('fails capture without sending a request when secure randomness is unavailable', async () => {
    vi.stubGlobal('crypto', undefined)
    const { iframe, send } = viewer()
    await expect(captureDesktopFrame(iframe, new AbortController().signal)).rejects.toThrow(
      'Secure desktop capture IDs are unavailable',
    )
    expect(send).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('rejects an unchanged reply without an accepted baseline', async () => {
    const { iframe, send } = viewer()
    const promise = captureDesktopFrame(iframe, new AbortController().signal)
    const rejected = expect(promise).rejects.toThrow('could not be captured')
    frameReply(iframe, present(frameRequests(send)[0]).requestId, {
      data: {
        type: 'opencuria:voice-frame',
        requestId: present(frameRequests(send)[0]).requestId,
        unchanged: true,
        captured_at: performance.timeOrigin + performance.now(),
      },
    })
    await rejected
  })

  it('rejects malformed framebuffer dimensions instead of assigning workspace display dimensions', async () => {
    const { iframe, send } = viewer()
    const promise = captureDesktopFrame(iframe, new AbortController().signal)
    const rejected = expect(promise).rejects.toThrow('could not be captured')
    frameReply(iframe, present(frameRequests(send)[0]).requestId, {
      data: {
        type: 'opencuria:voice-frame',
        requestId: present(frameRequests(send)[0]).requestId,
        blob: new Blob(['jpeg'], { type: 'image/jpeg' }),
        width: 0,
        height: 1080,
        captured_at: performance.timeOrigin,
      },
    })
    await rejected
  })
})

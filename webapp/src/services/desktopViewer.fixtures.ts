/**
 * A desktop viewer iframe on https://desktop.test whose posted messages a test
 * reads, and the frame replies that viewer sends back.
 */
import { vi } from 'vitest'

/** A 960x540 viewer in the document; `send` records what is posted to it. */
export function viewer(): { iframe: HTMLIFrameElement; send: ReturnType<typeof vi.fn> } {
  const iframe = document.createElement('iframe')
  iframe.src = 'https://desktop.test/viewer'
  iframe.dataset['voiceDesktop'] = ''
  iframe.dataset['voiceWorkspace'] = 'workspace-a'
  iframe.getBoundingClientRect = () => ({ width: 960, height: 540 }) as DOMRect
  document.body.append(iframe)
  const send = vi.fn()
  Object.defineProperty(iframe, 'contentWindow', { value: { postMessage: send } })
  return { iframe, send }
}

/** A valid 1920x1080 JPEG reply of the viewer to *requestId*; `overrides` replace event fields. */
export function frameReply(iframe: HTMLIFrameElement, requestId: string, overrides = {}): void {
  window.dispatchEvent(
    new MessageEvent('message', {
      origin: 'https://desktop.test',
      source: iframe.contentWindow,
      data: {
        type: 'opencuria:voice-frame',
        requestId,
        frameId: requestId,
        blob: new Blob(['jpeg'], { type: 'image/jpeg' }),
        width: 1920,
        height: 1080,
        captured_at: performance.timeOrigin + performance.now(),
      },
      ...overrides,
    }),
  )
}

/** The frame requests posted to the viewer, oldest first. */
export function frameRequests(
  send: ReturnType<typeof vi.fn>,
): { requestId: string; previousFrameId?: string }[] {
  return send.mock.calls
    .map((call) => call[0])
    .filter((data) => data.type === 'opencuria:voice-frame')
}

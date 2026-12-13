/**
 * Messages of the persistent desktop viewer iframe and the frame capture built
 * on them: a message counts only when it comes from that viewer and its
 * origin, and a capture reply only when it answers the request it was sent.
 */
import { isTrustedDesktopMessage } from '@/lib/desktopSurfaceRecovery'
import { createSecureUuid } from '@/lib/secureUuid'
import { VISUAL_MAX_FRAME_BYTES } from '@opencuria/chat-core/visualRecording'

const UNAVAILABLE = 'Desktop viewer is unavailable.'

/** A property of an untrusted message object. */
export function field(data: object, key: string): unknown {
  return Reflect.get(data, key)
}

/** Whether *value* is a frame width or height in pixels. */
export function validDimension(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 32768
}

/** A changed desktop frame as the viewer captured it. */
export interface DesktopFrame {
  blob: Blob
  width: number
  height: number
  capturedAt: number
  frameId: string
}

interface UnchangedDesktopFrame {
  unchanged: true
  capturedAt: number
}

type CapturedFrame = DesktopFrame | UnchangedDesktopFrame

/** The data of a trusted message from `iframe` when it is an object. */
export function trustedData(event: MessageEvent, iframe: HTMLIFrameElement | null): object | null {
  if (!isTrustedDesktopMessage(event, iframe, window.location.href)) return null
  const data: unknown = event.data
  return typeof data === 'object' && data !== null ? data : null
}

function validFrameId(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 80
}

function validJpeg(value: unknown): value is Blob {
  return (
    value instanceof Blob &&
    value.type === 'image/jpeg' &&
    value.size > 0 &&
    value.size <= VISUAL_MAX_FRAME_BYTES
  )
}

/** The frame a viewer answered with, or null when the answer is invalid. */
function capturedFrame(data: object, previousFrameId: string | undefined): CapturedFrame | null {
  const capturedAt = field(data, 'captured_at')
  if (typeof capturedAt !== 'number' || !Number.isFinite(capturedAt)) return null
  if (field(data, 'unchanged') === true)
    return previousFrameId ? { unchanged: true, capturedAt } : null
  const [frameId, blob, width, height] = ['frameId', 'blob', 'width', 'height'].map((key) =>
    field(data, key),
  )
  if (!validFrameId(frameId) || !validJpeg(blob)) return null
  if (!validDimension(width) || !validDimension(height)) return null
  return { frameId, blob, width, height, capturedAt }
}

/** Request changed pixels as JPEG, accepting only this viewer, origin and request. */
export function captureDesktopFrame(
  iframe: HTMLIFrameElement,
  signal: AbortSignal,
  previousFrameId?: string,
): Promise<CapturedFrame> {
  return new Promise((resolve, reject) => {
    const requestId = createSecureUuid()
    if (!requestId) {
      reject(new Error('Secure desktop capture IDs are unavailable in this browser.'))
      return
    }
    const release = (): void => {
      clearTimeout(timer)
      window.removeEventListener('message', onMessage)
      signal.removeEventListener('abort', onAbort)
    }
    const fail = (error: Error): void => {
      release()
      reject(error)
    }
    const onAbort = (): void => {
      fail(new Error('Desktop capture cancelled.'))
    }
    const onMessage = (event: MessageEvent): void => {
      const data = trustedData(event, iframe)
      if (!data || field(data, 'type') !== 'opencuria:voice-frame') return
      if (field(data, 'requestId') !== requestId) return
      const frame = capturedFrame(data, previousFrameId)
      if (!frame) {
        fail(new Error('The desktop frame could not be captured.'))
        return
      }
      release()
      resolve(frame)
    }
    const timer = setTimeout(() => {
      fail(new Error('Desktop capture timed out. Reopen the desktop and retry.'))
    }, 5000)
    window.addEventListener('message', onMessage)
    signal.addEventListener('abort', onAbort, { once: true })
    if (signal.aborted) {
      onAbort()
      return
    }
    const target = iframe.contentWindow
    if (!target) {
      fail(new Error(UNAVAILABLE))
      return
    }
    try {
      target.postMessage(
        { type: 'opencuria:voice-frame', requestId, previousFrameId },
        new URL(iframe.src, window.location.href).origin,
      )
    } catch {
      fail(new Error(UNAVAILABLE))
    }
  })
}

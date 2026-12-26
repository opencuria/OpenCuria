/**
 * Synchronized, workspace-scoped visual references for a voice recording.
 *
 * Observation is passive and starts with every dictation; it only produces a
 * result once the speaker actually points at a workspace image, the desktop
 * or a web preview. Desktop frames are captured lazily from the first pointer
 * on the desktop. A web preview's bridge reports its pages, pointer and
 * clicks (with the element under them), logs and requests instead of frames.
 * Wherever the mouse is recorded, it looks like a red laser pointer.
 */
import { shallowRef } from 'vue'
import { workspaceFiles } from '@/services/workspaceFiles'
import {
  captureDesktopFrame,
  field,
  trustedData,
  validDimension,
  type DesktopFrame,
} from '@/services/desktopFrameCapture'
import { VOICE_MAX_DURATION_MS } from '@opencuria/chat-core/voiceInput'
import {
  FrameCadence,
  PointerTimeline,
  VISUAL_FRAME_INTERVAL_MS,
  VISUAL_MAX_APP_EVENTS,
  VISUAL_MAX_PENDING_UPLOADS,
  VISUAL_MAX_TOTAL_BYTES,
  VISUAL_SAMPLE_INTERVAL_MS,
  appRecordingEvent,
  frameAt,
  imagePixel,
  isPagePath,
  isWorkspacePath,
  pointerElement,
  recordingFrameName,
  recordingFramesDirectory,
  type AppRecordingEvent,
  type PointerSample,
  type PointingResult,
  type PreviewRecordingContext,
} from '@opencuria/chat-core/visualRecording'
import { isRecord } from '@opencuria/chat-core/records'

export const activePointingWorkspace = shallowRef<string | null>(null)
export const pointingError = shallowRef<string | null>(null)
/** True once the active recording has linked a pointer or frame to an image/desktop. */
export const pointingEngaged = shallowRef(false)
const desktops = new Map<string, () => HTMLIFrameElement | null>()

/** A web preview on screen: its iframe, its origin and what recordings name it. */
export interface PointingPreview {
  iframe: HTMLIFrameElement
  /** The origin the iframe shows; recordings ask its bridge to observe. */
  origin: string
  /** Other origins whose messages count (the preview's port views). */
  accepts?: (origin: string) => boolean
  context: PreviewRecordingContext
}

const previews = new Map<string, () => PointingPreview | null>()
let activeOwner: symbol | null = null
// The centered hotspot keeps recorded coordinates at the laser's bright core.
const LASER_CURSOR = `url("data:image/svg+xml,${encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">' +
    '<circle cx="12" cy="12" r="10" fill="#ef4444" opacity=".18"/>' +
    '<circle cx="12" cy="12" r="6" fill="#ef4444" opacity=".35"/>' +
    '<circle cx="12" cy="12" r="3.5" fill="#ff2424" stroke="#fff" stroke-width="1"/>' +
    '</svg>',
)}") 12 12, crosshair`

/** Register the persistent viewer without exposing its authentication URL in logs. */
export function registerPointingDesktop(
  workspaceId: string,
  iframe: () => HTMLIFrameElement | null,
): () => void {
  desktops.set(workspaceId, iframe)
  return () => {
    if (desktops.get(workspaceId) === iframe) desktops.delete(workspaceId)
  }
}

/** Map a client point on the rendered image (including transforms) to natural pixels. */
function imagePoint(image: HTMLImageElement, point: { x: number; y: number }) {
  const rect = image.getBoundingClientRect()
  return imagePixel(
    point,
    { x: rect.left, y: rect.top, width: rect.width, height: rect.height },
    { width: image.naturalWidth, height: image.naturalHeight },
  )
}

/** Register the web preview a workspace shows next to the chat. */
export function registerPointingPreview(
  workspaceId: string,
  preview: () => PointingPreview | null,
): () => void {
  previews.set(workspaceId, preview)
  return () => {
    if (previews.get(workspaceId) === preview) previews.delete(workspaceId)
  }
}

/** Whether an iframe is laid out and shown (not a hidden side panel tab). */
function shownFrame(iframe: HTMLIFrameElement): boolean {
  const rect = iframe.getBoundingClientRect()
  const style = getComputedStyle(iframe)
  const shown = style.visibility !== 'hidden' && style.display !== 'none'
  return rect.width > 1 && rect.height > 1 && shown
}

interface Point {
  x: number
  y: number
}

interface FrameSize {
  width: number
  height: number
}

type DesktopPoint = Point & FrameSize
type ResolvedPoint = Omit<PointerSample, 'event' | 't_ms'>

/** A pointer report of the desktop viewer that passed validation. */
interface DesktopPointerReport extends DesktopPoint {
  t_ms: number
  event: 'move' | 'down' | 'up'
}

interface PointingRecording {
  stop(): Promise<PointingResult | null>
  cancel(): void
  audioActivity(): void
}

const POINTER_EVENTS = ['pointermove', 'pointerdown', 'pointerup'] as const
const NO_POINT: ResolvedPoint = { x: null, y: null, target: null }

function within(value: unknown, size: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value < size
}

function isPointerKind(kind: unknown): kind is DesktopPointerReport['event'] {
  return kind === 'move' || kind === 'down' || kind === 'up'
}

/** The desktop point of a viewer report when its frame size and coordinates are valid. */
function desktopPointOf(data: object): DesktopPoint | null {
  const [width, height, x, y] = ['width', 'height', 'x', 'y'].map((key) => field(data, key))
  if (!validDimension(width) || !validDimension(height)) return null
  return within(x, width) && within(y, height) ? { x, y, width, height } : null
}

/** A valid pointer report of a preview's bridge: its event and resolved point. */
function pageReport(
  data: Record<string, unknown>,
): { event: DesktopPointerReport['event']; point: ResolvedPoint } | null {
  const event = data['event']
  const path = data['url']
  const [width, height, x, y] = ['width', 'height', 'x', 'y'].map((key) => data[key])
  if (!isPointerKind(event) || typeof path !== 'string' || !isPagePath(path)) return null
  if (!validDimension(width) || !validDimension(height)) return null
  if (!within(x, width) || !within(y, height)) return null
  const element = pointerElement(isRecord(data['element']) ? data['element'] : null)
  return {
    event,
    point: { x, y, target: { kind: 'page', path, width, height }, ...(element ? { element } : {}) },
  }
}

/** One pointing recording; see `startPointing`. */
class PointingSession implements PointingRecording {
  private readonly owner: symbol
  private readonly pointers = new PointerTimeline()
  private readonly frames: PointingResult['frames'] = []
  private readonly events: AppRecordingEvent[] = []
  private observedPreview: PointingPreview | null = null
  private previewContext: PreviewRecordingContext | null = null
  /** The last point a web preview reported; the 100 ms samples repeat it. */
  private pagePoint: ResolvedPoint | null = null
  private readonly frameSizes = new Map<string, FrameSize>()
  private readonly abort = new AbortController()
  // Stopping keeps in-flight frame uploads; only cancelling aborts them.
  private readonly uploadAbort = new AbortController()
  private readonly pendingUploads = new Set<Promise<void>>()
  private readonly cadence: FrameCadence
  private readonly cursorStyle: HTMLStyleElement
  private readonly originEpoch: number
  private lastPoint: Point | null = null
  private desktopPoint: DesktopPoint | null = null
  private observedViewer: HTMLIFrameElement | null = null
  private stopped = false
  private cancelled = false
  private engaged = false
  // Desktop frames are only worth capturing once the speaker points at the desktop.
  private desktopRequested = false
  private failure: Error | null = null
  private pendingCapture: Promise<void> | null = null
  private totalBytes = 0
  private previousFrameId: string | undefined
  private lastDesktopPosition: Point | null = null
  private cursorImage: HTMLImageElement | null = null
  private sampleTimer: ReturnType<typeof setInterval> | undefined
  private frameTimer: ReturnType<typeof setInterval> | undefined

  constructor(
    private readonly workspaceId: string,
    private readonly recordingId: string,
    private readonly originMs: number,
  ) {
    this.owner = Symbol(recordingId)
    this.cadence = new FrameCadence(originMs)
    this.originEpoch = performance.timeOrigin + originMs
    this.cursorStyle = document.createElement('style')
    this.cursorStyle.textContent = `[data-voice-pointing-cursor] { cursor: ${LASER_CURSOR} !important; }`
  }

  readonly audioActivity = (): void => {
    if (this.stopped || this.failure) return
    this.cadence.activity(performance.now())
  }

  start(): void {
    activeOwner = this.owner
    pointingError.value = null
    pointingEngaged.value = false
    activePointingWorkspace.value = this.workspaceId
    document.head.append(this.cursorStyle)
    this.sampleTimer = setInterval(() => {
      this.sample('move')
    }, VISUAL_SAMPLE_INTERVAL_MS)
    this.frameTimer = setInterval(this.capture, VISUAL_FRAME_INTERVAL_MS)
    for (const name of POINTER_EVENTS) document.addEventListener(name, this.pointer, true)
    document.addEventListener('pointerout', this.onOut, true)
    window.addEventListener('blur', this.onBlur)
    window.addEventListener('message', this.desktopPointer)
    window.addEventListener('message', this.previewMessage)
    document.addEventListener('visibilitychange', this.visibility)
    queueMicrotask(this.capture)
  }

  private showImageCursor(image: HTMLImageElement | null): void {
    if (this.cursorImage === image) return
    this.cursorImage?.removeAttribute('data-voice-pointing-cursor')
    this.cursorImage = image
    this.cursorImage?.setAttribute('data-voice-pointing-cursor', '')
  }

  private elapsed(): number {
    return Math.max(0, Math.round(performance.now() - this.originMs))
  }

  private engage(): void {
    if (this.engaged) return
    this.engaged = true
    if (activeOwner === this.owner) pointingEngaged.value = true
  }

  /** The speaker referenced an image or the desktop, even if its capture failed. */
  private visual(): boolean {
    return this.engaged || this.desktopRequested
  }

  private fail(error: Error): void {
    this.failure = error
    this.showImageCursor(null)
    this.release()
    if (activeOwner === this.owner && this.visual()) pointingError.value = error.message
  }

  /** Nothing is recorded any more: the desktop and the preview stop reporting. */
  private release(): void {
    if (this.observedViewer) this.observe(this.observedViewer, false)
    if (this.observedPreview) this.observePreview(this.observedPreview, false)
  }

  private observe(iframe: HTMLIFrameElement, enabled: boolean): void {
    try {
      const size = this.frameSizes.get(this.frames[this.frames.length - 1]?.path ?? '')
      iframe.contentWindow?.postMessage(
        {
          type: 'opencuria:voice-observe',
          sessionId: this.recordingId,
          enabled,
          cursor: LASER_CURSOR,
          frameWidth: size?.width ?? 0,
          frameHeight: size?.height ?? 0,
        },
        new URL(iframe.src, window.location.href).origin,
      )
    } catch {
      /* A navigating viewer will be retried on the next observation. */
    }
  }

  private visibleViewer(): HTMLIFrameElement | null {
    const iframe = desktops.get(this.workspaceId)?.()
    if (
      !iframe?.hasAttribute('data-voice-desktop') ||
      iframe.dataset['voiceWorkspace'] !== this.workspaceId
    )
      return null
    return shownFrame(iframe) ? iframe : null
  }

  private observePreview(preview: PointingPreview, enabled: boolean): void {
    try {
      preview.iframe.contentWindow?.postMessage(
        {
          type: 'opencuria:preview-observe',
          sessionId: this.recordingId,
          enabled,
          cursor: LASER_CURSOR,
        },
        preview.origin,
      )
    } catch {
      /* A navigating preview is asked again on the next observation. */
    }
  }

  /** Keep the preview on screen observed (its pages reload the bridge). */
  private syncPreview(): void {
    const candidate = previews.get(this.workspaceId)?.() ?? null
    const preview = candidate && shownFrame(candidate.iframe) ? candidate : null
    const previous = this.observedPreview
    if (previous && previous.iframe !== preview?.iframe) {
      this.observePreview(previous, false)
      this.pagePoint = null
    }
    this.observedPreview = preview
    if (preview) this.observePreview(preview, true)
  }

  /** The preview's message data, when it is one of ours for this recording. */
  private previewData(event: MessageEvent): Record<string, unknown> | null {
    const preview = this.observedPreview
    const data: unknown = event.data
    if (!preview) return null
    const known = event.origin === preview.origin || preview.accepts?.(event.origin) === true
    if (event.source !== preview.iframe.contentWindow || !known) return null
    return isRecord(data) && data['sessionId'] === this.recordingId ? data : null
  }

  private readonly previewMessage = (event: MessageEvent): void => {
    if (this.stopped || this.failure) return
    const data = this.previewData(event)
    if (!data) return
    const kind = data['type']
    if (kind === 'opencuria:preview-pointer') this.pagePointer(data)
    else if (kind === 'opencuria:preview-event' && isRecord(data['event']))
      this.keepEvent(data['event'], data['event']['t'])
    else if (kind === 'opencuria:preview-page')
      this.keepEvent(
        { kind: 'page', url: data['url'], message: data['title'], texts: data['texts'] },
        data['observed_at'],
      )
  }

  private keepEvent(fields: Record<string, unknown>, observedAt: unknown): void {
    const t_ms = this.reportTime(observedAt)
    if (t_ms === null || this.events.length >= VISUAL_MAX_APP_EVENTS) return
    const event = appRecordingEvent({ ...fields, t_ms })
    if (event) this.events.push(event)
  }

  /** A pointer on the preview's page: the element under it names what it is. */
  private pagePointer(data: Record<string, unknown>): void {
    const t_ms = this.reportTime(data['observed_at'])
    if (t_ms === null) return
    if (data['event'] === 'leave') {
      this.leave()
      return
    }
    const report = pageReport(data)
    if (report) this.keepPagePoint(report.event, report.point, t_ms)
  }

  private keepPagePoint(
    event: DesktopPointerReport['event'],
    point: ResolvedPoint,
    t_ms: number,
  ): void {
    const previous = this.pagePoint
    if (event !== 'move' || previous?.x !== point.x || previous.y !== point.y) this.audioActivity()
    this.lastPoint = null
    this.desktopPoint = null
    this.showImageCursor(null)
    this.pagePoint = point
    this.previewContext = this.observedPreview?.context ?? this.previewContext
    // The 100 ms samples repeat the point; presses are kept as they come.
    if (event !== 'move') this.sample(event, t_ms)
  }

  private syncViewer(): HTMLIFrameElement | null {
    const iframe = this.visibleViewer()
    if (this.observedViewer && this.observedViewer !== iframe) {
      this.observe(this.observedViewer, false)
      this.desktopPoint = null
      this.lastDesktopPosition = null
      this.previousFrameId = undefined
      this.cadence.reset()
    }
    this.observedViewer = iframe
    if (iframe) this.observe(iframe, true)
    return iframe
  }

  private desktopTarget(desktopPoint: DesktopPoint, t_ms: number): ResolvedPoint {
    const frame = frameAt(this.frames, t_ms)
    const size = frame && this.frameSizes.get(frame.path)
    if (!frame || size?.width !== desktopPoint.width || size.height !== desktopPoint.height)
      return NO_POINT
    const { x, y, width, height } = desktopPoint
    return { x, y, target: { kind: 'desktop', path: frame.path, width, height } }
  }

  private imageTarget(point: Point): ResolvedPoint {
    const element = document.elementFromPoint(point.x, point.y)
    const image = element?.closest<HTMLImageElement>('img[data-voice-image-path]')
    const path = image?.dataset['voiceImagePath']
    if (image?.dataset['voiceWorkspace'] !== this.workspaceId || !isWorkspacePath(path))
      return NO_POINT
    const pixel = imagePoint(image, point)
    if (!pixel) return NO_POINT
    this.showImageCursor(image)
    return {
      ...pixel,
      target: { kind: 'image', path, width: image.naturalWidth, height: image.naturalHeight },
    }
  }

  private resolvePoint(t_ms: number): ResolvedPoint {
    const hidden = document.visibilityState === 'hidden'
    if (this.stopped || this.failure || t_ms > VOICE_MAX_DURATION_MS || hidden) {
      this.showImageCursor(null)
      return NO_POINT
    }
    if (this.desktopPoint && this.observedViewer) {
      this.showImageCursor(null)
      return this.desktopTarget(this.desktopPoint, t_ms)
    }
    if (this.pagePoint) return this.pagePoint
    const resolved = this.lastPoint ? this.imageTarget(this.lastPoint) : NO_POINT
    if (!resolved.target) this.showImageCursor(null)
    return resolved
  }

  private sample(event: PointerSample['event'], t_ms = this.elapsed()): void {
    if (this.stopped || this.failure) return
    if (t_ms > VOICE_MAX_DURATION_MS) {
      this.showImageCursor(null)
      this.release()
      return
    }
    const point = this.resolvePoint(t_ms)
    if (point.target) this.engage()
    if (this.pointers.add({ t_ms, event, ...point }) === 'full')
      this.fail(new Error('The pointing recording reached its event limit.'))
  }

  private readonly pointer = (event: PointerEvent): void => {
    const last = this.lastPoint
    const moved = last?.x !== event.clientX || last.y !== event.clientY
    if (event.type !== 'pointermove' || moved) this.audioActivity()
    this.desktopPoint = null
    this.pagePoint = null
    this.lastPoint = { x: event.clientX, y: event.clientY }
    if (event.type === 'pointerdown') this.sample('down')
    else if (event.type === 'pointerup') this.sample('up')
    else this.resolvePoint(this.elapsed())
  }

  private leave(): void {
    this.lastPoint = null
    this.desktopPoint = null
    this.pagePoint = null
    this.lastDesktopPosition = null
    this.showImageCursor(null)
    this.sample('leave')
  }

  private readonly onOut = (event: PointerEvent): void => {
    if (!event.relatedTarget) this.leave()
  }

  private readonly onBlur = (): void => {
    // Focusing an iframe blurs the parent window without leaving the desktop.
    const focused = document.activeElement
    if (focused !== this.observedViewer && focused !== this.observedPreview?.iframe) this.leave()
  }

  private readonly visibility = (): void => {
    if (document.visibilityState === 'hidden') this.leave()
  }

  /** Recording time of a viewer timestamp, or null when it is invalid or in the future. */
  private reportTime(observedAt: unknown): number | null {
    if (typeof observedAt !== 'number' || !Number.isFinite(observedAt)) return null
    const t_ms = Math.round(observedAt - this.originEpoch)
    return t_ms < 0 || t_ms > this.elapsed() + 100 ? null : t_ms
  }

  /** The viewer's pointer report, `'leave'`, or null when it is not one of ours or invalid. */
  private desktopReport(event: MessageEvent): DesktopPointerReport | 'leave' | null {
    const data = trustedData(event, this.observedViewer)
    if (
      !data ||
      field(data, 'type') !== 'opencuria:voice-pointer' ||
      field(data, 'sessionId') !== this.recordingId
    )
      return null
    const t_ms = this.reportTime(field(data, 'observed_at'))
    if (t_ms === null) return null
    const kind = field(data, 'event')
    if (kind === 'leave') return 'leave'
    if (!isPointerKind(kind)) return null
    const point = desktopPointOf(data)
    return point ? { ...point, t_ms, event: kind } : null
  }

  private readonly desktopPointer = (event: MessageEvent): void => {
    const report = this.desktopReport(event)
    if (report === 'leave') {
      this.leave()
      return
    }
    if (!report) return
    const position = this.lastDesktopPosition
    // Viewer heartbeats repeat the same point even when the mouse is still.
    const moved = position?.x !== report.x || position.y !== report.y
    if (report.event !== 'move' || moved) this.audioActivity()
    this.lastDesktopPosition = { x: report.x, y: report.y }
    this.lastPoint = null
    this.desktopPoint = { x: report.x, y: report.y, width: report.width, height: report.height }
    // The parent supplies regular 100 ms move samples; retain discrete clicks.
    if (report.event !== 'move') this.sample(report.event, report.t_ms)
    if (!this.desktopRequested) {
      this.desktopRequested = true
      this.capture()
    }
  }

  private captureBlocked(): boolean {
    const hidden = document.visibilityState === 'hidden'
    return this.stopped || !!this.failure || hidden || this.elapsed() > VOICE_MAX_DURATION_MS
  }

  /** Renew viewer observation; capture frames only after the desktop was pointed at. */
  private readonly capture = (): void => {
    if (this.captureBlocked()) return
    this.syncPreview()
    const iframe = this.syncViewer()
    if (!this.desktopRequested || this.pendingCapture || !iframe) return
    // Observation stays live at 500 ms, independently of the capture cadence.
    // Every five seconds without speech or mouse activity doubles the interval.
    if (!this.cadence.due(performance.now())) return
    this.cadence.captured(performance.now())
    this.pendingCapture = this.captureFrame(iframe)
      .catch((error: unknown) => {
        if (!this.cancelled && !this.stopped)
          this.fail(error instanceof Error ? error : new Error('Desktop recording failed.'))
      })
      .finally(() => {
        this.pendingCapture = null
      })
  }

  private async captureFrame(iframe: HTMLIFrameElement): Promise<void> {
    const frame = await captureDesktopFrame(iframe, this.abort.signal, this.previousFrameId)
    const t_ms = Math.round(frame.capturedAt - this.originEpoch)
    const stale = this.stopped || this.cancelled || iframe !== this.observedViewer
    if (stale || t_ms > VOICE_MAX_DURATION_MS) return
    if (t_ms < 0 || t_ms > this.elapsed() + 100)
      throw new Error('The desktop returned an invalid frame timestamp.')
    if ('unchanged' in frame) return
    if (this.pendingUploads.size >= VISUAL_MAX_PENDING_UPLOADS)
      throw new Error('Desktop uploads are too slow to keep recording.')
    this.totalBytes += frame.blob.size
    if (this.totalBytes > VISUAL_MAX_TOTAL_BYTES)
      throw new Error('The visual recording reached its size limit.')
    this.keepFrame(iframe, frame, t_ms)
  }

  private keepFrame(iframe: HTMLIFrameElement, frame: DesktopFrame, t_ms: number): void {
    const directory = recordingFramesDirectory(this.recordingId)
    const filename = recordingFrameName(this.frames.length)
    const path = `${directory}/${filename}`
    this.frameSizes.set(path, { width: frame.width, height: frame.height })
    this.frames.push({ t_ms, path })
    this.previousFrameId = frame.frameId
    this.engage()
    this.observe(iframe, !this.failure)
    this.upload(directory, filename, frame.blob)
  }

  private upload(directory: string, filename: string, body: Blob): void {
    const upload = workspaceFiles()
      .upload(this.workspaceId, {
        directory,
        filename,
        body,
        conflict: 'replace',
        signal: this.uploadAbort.signal,
      })
      .then(
        () => undefined,
        (error: unknown) => {
          if (!this.cancelled)
            this.fail(
              error instanceof Error ? error : new Error('Desktop recording upload failed.'),
            )
        },
      )
      .finally(() => {
        this.pendingUploads.delete(upload)
      })
    this.pendingUploads.add(upload)
  }

  private cleanup(): void {
    this.stopped = true
    this.abort.abort()
    this.showImageCursor(null)
    this.cursorStyle.remove()
    clearInterval(this.sampleTimer)
    clearInterval(this.frameTimer)
    for (const name of POINTER_EVENTS) document.removeEventListener(name, this.pointer, true)
    document.removeEventListener('pointerout', this.onOut, true)
    window.removeEventListener('blur', this.onBlur)
    window.removeEventListener('message', this.desktopPointer)
    window.removeEventListener('message', this.previewMessage)
    document.removeEventListener('visibilitychange', this.visibility)
    this.release()
    this.observedViewer = null
    this.observedPreview = null
    if (activeOwner === this.owner) {
      activePointingWorkspace.value = null
      activeOwner = null
    }
  }

  async stop(): Promise<PointingResult | null> {
    if (!this.stopped) this.leave()
    this.cleanup()
    await this.pendingCapture
    await Promise.all(this.pendingUploads)
    if (this.cancelled) throw new Error('Pointing recording cancelled.')
    if (this.failure && this.visual()) throw this.failure
    // Plain dictation: nothing was pointed at, so nothing visual is attached.
    if (!this.engaged) return null
    const preview = this.previewContext
    return {
      pointers: this.pointers.result(),
      frames: this.frames,
      ...(preview ? { events: this.events, preview } : {}),
    }
  }

  cancel(): void {
    this.cancelled = true
    this.cleanup()
    this.abort.abort()
    this.uploadAbort.abort()
  }
}

/**
 * Observe image, desktop and preview pointers without intercepting them.
 * `stop()` resolves to `null` when nothing was pointed at during the recording.
 */
export function startPointing(
  workspaceId: string,
  recordingId: string,
  originMs: number,
): PointingRecording {
  if (activePointingWorkspace.value) throw new Error('A pointing recording is already active.')
  if (!workspaceId || !/^[0-9a-f-]{36}$/i.test(recordingId)) throw new Error('Invalid recording.')
  const session = new PointingSession(workspaceId, recordingId, originMs)
  session.start()
  return {
    audioActivity: session.audioActivity,
    stop: () => session.stop(),
    cancel: () => {
      session.cancel()
    },
  }
}

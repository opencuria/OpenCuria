/**
 * Pointer and viewport math of the desktop panel. All functions are worklets:
 * gestures run them on the UI thread so the native cursor follows the finger
 * without waiting for JavaScript.
 *
 * Coordinates: the framebuffer (`fb`) is the remote desktop in pixels. The
 * screen box shows it at `box` points; `zoom` ≥ 1 enlarges the content to
 * `box * zoom` and `panX/panY` is the visible window's offset into it. The
 * viewer page keeps one layout size (`viewerPageSize`); zoom only scales it.
 */

export interface Size {
  width: number;
  height: number;
}

export interface Point {
  x: number;
  y: number;
}

/** What the screen box shows: the framebuffer, zoomed and panned. */
export interface ViewState {
  fb: Size;
  box: Size;
  zoom: number;
  pan: Point;
}

/** Largest zoom: one framebuffer pixel per point, at least 2×, at most 6×. */
export function maxZoomFor(fb: Size, box: Size): number {
  "worklet";
  if (box.width <= 0) return 1;
  return Math.min(6, Math.max(2, fb.width / box.width));
}

export function clamp(value: number, min: number, max: number): number {
  "worklet";
  return Math.min(max, Math.max(min, value));
}

/**
 * Pointer acceleration like a laptop trackpad: slow strokes are precise,
 * fast flicks cross the screen. `speed` is the finger speed in points/ms.
 * @internal Exported for its tests.
 */
export function pointerGain(speed: number): number {
  "worklet";
  const t = clamp((speed - 0.05) / (1.4 - 0.05), 0, 1);
  const eased = t * t * (3 - 2 * t);
  return 0.6 + eased * 1.9;
}

/** One finger stroke on the trackpad: points moved and the finger's speed. */
export interface Stroke {
  delta: Point;
  /** Finger speed in points/ms. */
  speed: number;
}

/**
 * Move the pointer by a finger stroke. Movement is defined on the visible
 * screen, so zooming in automatically makes the pointer finer.
 */
export function movePointer(
  pointer: Point,
  { delta, speed }: Stroke,
  { fb, box, zoom }: Omit<ViewState, "pan">,
): Point {
  "worklet";
  if (box.width <= 0 || box.height <= 0) return pointer;
  const gain = pointerGain(speed);
  const perPoint = fb.width / (box.width * zoom);
  return {
    x: clamp(pointer.x + delta.x * gain * perPoint, 0, fb.width - 1),
    y: clamp(pointer.y + delta.y * gain * perPoint, 0, fb.height - 1),
  };
}

/** The pan range of a zoomed view. */
export function clampPan(pan: Point, box: Size, zoom: number): Point {
  "worklet";
  return {
    x: clamp(pan.x, 0, Math.max(0, box.width * zoom - box.width)),
    y: clamp(pan.y, 0, Math.max(0, box.height * zoom - box.height)),
  };
}

/** Where the pointer appears inside the screen box, in points. */
export function pointerOnScreen(pointer: Point, view: ViewState): Point {
  "worklet";
  const { fb, box, zoom, pan } = view;
  return {
    x: (pointer.x / fb.width) * box.width * zoom - pan.x,
    y: (pointer.y / fb.height) * box.height * zoom - pan.y,
  };
}

/** The framebuffer pixel under a point of the screen box. */
export function screenToFramebuffer(point: Point, view: ViewState): Point {
  "worklet";
  const { fb, box, zoom, pan } = view;
  if (box.width <= 0 || box.height <= 0) return { x: 0, y: 0 };
  return {
    x: clamp(
      ((point.x + pan.x) / (box.width * zoom)) * fb.width,
      0,
      fb.width - 1,
    ),
    y: clamp(
      ((point.y + pan.y) / (box.height * zoom)) * fb.height,
      0,
      fb.height - 1,
    ),
  };
}

/** How far `at` must move to stay `margin` inside `[0, length]`. */
function intoMargin(at: number, length: number, margin: number): number {
  "worklet";
  if (at < margin) return at - margin;
  if (at > length - margin) return at - (length - margin);
  return 0;
}

/** Keep the pointer inside the visible window (with a margin) while zoomed. */
export function followPointer(
  pointer: Point,
  view: ViewState,
  margin = 28,
): Point {
  "worklet";
  const { box, zoom, pan } = view;
  if (zoom <= 1) return { x: 0, y: 0 };
  const at = pointerOnScreen(pointer, view);
  const x =
    pan.x + intoMargin(at.x, box.width, Math.min(margin, box.width / 4));
  const y =
    pan.y + intoMargin(at.y, box.height, Math.min(margin, box.height / 4));
  return clampPan({ x, y }, box, zoom);
}

/** Zoom to `next` while keeping the content under `focal` (box points) fixed. */
export function zoomAround(
  { zoom, pan, box }: Omit<ViewState, "fb">,
  next: number,
  focal: Point,
): Point {
  "worklet";
  const ratio = next / zoom;
  return clampPan(
    {
      x: (pan.x + focal.x) * ratio - focal.x,
      y: (pan.y + focal.y) * ratio - focal.y,
    },
    box,
    next,
  );
}

/**
 * Layout size of the viewer page, in the box's aspect ratio. Zooming only
 * scales this page natively, so it never re-lays out the WebView. One device
 * pixel per framebuffer pixel is all the detail the remote screen has; the
 * page is at least the box and at most twice its width, so a fitted view is
 * never scaled down far enough to shimmer.
 */
export function viewerPageSize(fb: Size, box: Size, pixelRatio: number): Size {
  "worklet";
  if (fb.width <= 0 || box.width <= 0 || box.height <= 0 || pixelRatio <= 0)
    return { width: box.width, height: box.height };
  const width = clamp(fb.width / pixelRatio, box.width, box.width * 2);
  return { width, height: (width * box.height) / box.width };
}

/** The largest box of the framebuffer's aspect ratio inside `area`. */
export function fitBox(fb: Size, area: Size): Size {
  "worklet";
  if (fb.width <= 0 || fb.height <= 0 || area.width <= 0 || area.height <= 0)
    return { width: 0, height: 0 };
  const scale = Math.min(area.width / fb.width, area.height / fb.height);
  return {
    width: Math.floor(fb.width * scale),
    height: Math.floor(fb.height * scale),
  };
}

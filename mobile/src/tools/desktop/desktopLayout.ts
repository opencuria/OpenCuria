import { fitBox, type Size } from "./pointerMath";

export const GAP = 12;
const TRACKPAD_MIN_HEIGHT = 140;
/** Trackpad height kept while the keyboard covers the lower half. */
const TRACKPAD_MIN_KEYBOARD = 96;
/** Landscape windows lower than this are phones: the desktop goes full screen. */
const FULLSCREEN_MAX_HEIGHT = 600;
/** Share of a landscape body the screen takes next to the trackpad. */
const LANDSCAPE_SCREEN_SHARE = 0.62;

/** What the panel's layout depends on. */
export interface LayoutInput {
  /** The panel's body as laid out natively. */
  area: Size;
  fb: Size;
  insets: { top: number; left: number; right: number };
  landscape: boolean;
  fullscreen: boolean;
  /** Whether the keyboard is open; its height includes the accessory bar. */
  keyboard: { open: boolean; height: number };
  bottomInset: number;
}

export interface DesktopLayout {
  /** The screen box, in points. */
  box: Size;
  /** Portrait: the screen spans the full width flush under the status bar. */
  edgeToEdge: boolean;
  /** Height of the body without its bottom padding (bottom inset + GAP). */
  body: number;
  /** Bottom padding below the body's content. */
  bottom: number;
  trackpadMin: number;
}

/** Tablets keep screen and trackpad side by side in landscape. */
export function isFullscreen(active: boolean, window: Size): boolean {
  return (
    active &&
    window.width > window.height &&
    window.height < FULLSCREEN_MAX_HEIGHT
  );
}

/** The screen box when it is not edge to edge or full screen. */
function framedBox(
  { fb, area, landscape }: LayoutInput,
  body: number,
  trackpadMin: number,
): Size {
  if (landscape)
    return fitBox(fb, {
      width: (area.width - GAP * 2) * LANDSCAPE_SCREEN_SHARE,
      height: Math.max(0, body - GAP),
    });
  return fitBox(fb, {
    width: area.width - GAP * 2,
    height: Math.max(0, body - GAP * 2 - trackpadMin),
  });
}

/**
 * Where the screen goes: full screen clear of notch and system bars (the home
 * indicator may overlap), edge to edge in portrait whenever the trackpad keeps
 * its minimum height below it, else a framed pane fitted to the space.
 */
export function desktopLayout(input: LayoutInput): DesktopLayout {
  const { area, fb, keyboard } = input;
  const bottom = keyboard.open ? keyboard.height : input.bottomInset;
  const trackpadMin = keyboard.open
    ? TRACKPAD_MIN_KEYBOARD
    : TRACKPAD_MIN_HEIGHT;
  const body = Math.max(0, area.height - bottom - GAP);
  const fullHeight = fb.width > 0 ? (area.width * fb.height) / fb.width : 0;
  const edgeToEdge =
    !input.landscape &&
    area.width > 0 &&
    fullHeight <= body - GAP - trackpadMin;
  const layout = { edgeToEdge, body, bottom, trackpadMin };
  if (input.fullscreen) {
    const { insets } = input;
    const free = {
      width: area.width - insets.left - insets.right,
      height: area.height - insets.top,
    };
    return { ...layout, box: fitBox(fb, free) };
  }
  if (edgeToEdge)
    return { ...layout, box: { width: area.width, height: fullHeight } };
  return { ...layout, box: framedBox(input, body, trackpadMin) };
}

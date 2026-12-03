/** Scaling the fixed-resolution desktop into its viewport. */
import type { CSSProperties } from 'vue'

interface Size {
  width: number
  height: number
}

/** Fit the desktop into the viewport: never enlarged, never below 10 %. */
export function fitDesktopScale(viewport: Size, desktop: Size): number {
  if (viewport.width <= 0 || viewport.height <= 0) return 1
  const fit = Math.min(
    viewport.width / Math.max(desktop.width, 1),
    viewport.height / Math.max(desktop.height, 1),
  )
  return Math.max(Math.min(fit, 1), 0.1)
}

/** The desktop at its own resolution, in CSS pixels. */
export function desktopPixels(desktop: Size): CSSProperties {
  return { width: `${String(desktop.width)}px`, height: `${String(desktop.height)}px` }
}

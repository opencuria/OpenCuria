/**
 * Where the companion sheet rests and where a drag takes it: its heights at
 * the half and full detents and the detent a released drag settles on. The
 * functions are worklets, so the sheet's gestures run them on the UI thread.
 */

export type SheetDetent = "half" | "full";

/** Gap above the sheet at full height, below the status bar. */
export const SHEET_TOP_GAP = 8;
/** Share of the screen the sheet takes at half height. */
const HALF_SHARE = 0.6;
const MIN_HALF = 360;
/** Drag distance and speed that move the sheet to the next detent. */
const DETENT_DISTANCE = 64;
const DETENT_VELOCITY = 600;
const DISMISS_DISTANCE = 120;
const DISMISS_VELOCITY = 1100;

/** Heights of the sheet at its two detents, in points. */
export interface SheetGeometry {
  full: number;
  half: number;
}

/** The sheet's detent heights on a screen `windowHeight` tall below `topInset`. */
export function sheetGeometry(
  windowHeight: number,
  topInset: number,
): SheetGeometry {
  const full = Math.max(0, windowHeight - topInset - SHEET_TOP_GAP);
  const half = Math.round(
    Math.min(full, Math.max(MIN_HALF, windowHeight * HALF_SHARE)),
  );
  return { full, half };
}

/**
 * How far the sheet's content, always laid out at full height, reaches below
 * the screen at `offset` (0 at full height). Between half and full height it
 * is the offset itself, so the composer docked to the content's bottom stays
 * on the screen's edge. Below half height the composer leaves with the sheet.
 */
export function sheetHiddenBottom(
  offset: number,
  geometry: SheetGeometry,
): number {
  "worklet";
  return Math.min(offset, geometry.full - geometry.half);
}

/**
 * Where a drag that began at `start` and was released at `offset` with
 * `velocity` (points per second, down positive) takes the sheet. A short drag
 * or flick moves it one detent; from full height a flick only reaches half
 * height, unless the sheet was already pulled below it.
 */
export function sheetReleaseTarget(
  start: number,
  offset: number,
  velocity: number,
  geometry: SheetGeometry,
): SheetDetent | "dismiss" {
  "worklet";
  const restHalf = geometry.full - geometry.half;
  const fromFull = start < restHalf / 2;
  if (
    offset > restHalf + DISMISS_DISTANCE ||
    (velocity > DISMISS_VELOCITY && (!fromFull || offset > restHalf))
  )
    return "dismiss";
  if (fromFull)
    return velocity > DETENT_VELOCITY || offset > DETENT_DISTANCE
      ? "half"
      : "full";
  return velocity < -DETENT_VELOCITY || offset < restHalf - DETENT_DISTANCE
    ? "full"
    : "half";
}

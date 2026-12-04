/** Helpers for pans that decide themselves when a touch becomes theirs. */
import type { GestureStateManager } from "react-native-gesture-handler";

/** Where and when the touch began. */
export interface TouchStart {
  x: number;
  y: number;
  time: number;
}

/** How far the touch moved since it began, and for how long. */
export interface TouchTravel {
  dx: number;
  dy: number;
  heldMs: number;
}

/** The pan fails, activates, or keeps waiting (`null`). */
export type PanDecision = "fail" | "activate" | null;

export function touchTravel(
  touch: { absoluteX: number; absoluteY: number },
  start: TouchStart,
  now: number,
): TouchTravel {
  "worklet";
  return {
    dx: touch.absoluteX - start.x,
    dy: touch.absoluteY - start.y,
    heldMs: now - start.time,
  };
}

/** Hands the touch on or claims it, as decided; waits otherwise. */
export function applyPanDecision(
  manager: Pick<GestureStateManager, "fail" | "activate">,
  decision: PanDecision,
): void {
  "worklet";
  if (decision === "fail") manager.fail();
  else if (decision === "activate") manager.activate();
}

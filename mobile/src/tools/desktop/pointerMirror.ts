import { clamp, type Point, type Size } from "./pointerMath";

/** The native cursor's shared values (only written from here). */
interface CursorValues {
  pointerX: { set: (value: number) => void };
  pointerY: { set: (value: number) => void };
}

/**
 * The JavaScript copy of the remote pointer. Shared values written from
 * JavaScript reach the UI thread later, so input is sent from this copy;
 * `moveTo` also moves the native cursor.
 */
export class PointerMirror {
  x: number;
  y: number;

  constructor(
    private readonly viewport: CursorValues,
    start: Point,
  ) {
    this.x = start.x;
    this.y = start.y;
  }

  /** The native cursor already moved there (the trackpad moved it). */
  follow(x: number, y: number): void {
    this.x = x;
    this.y = y;
  }

  /** Moves the pointer and the native cursor. */
  moveTo(x: number, y: number): void {
    this.follow(x, y);
    this.viewport.pointerX.set(x);
    this.viewport.pointerY.set(y);
  }

  /** Keeps the pointer on a framebuffer of another size. */
  fit(fb: Size): void {
    this.moveTo(
      clamp(this.x, 0, fb.width - 1),
      clamp(this.y, 0, fb.height - 1),
    );
  }
}

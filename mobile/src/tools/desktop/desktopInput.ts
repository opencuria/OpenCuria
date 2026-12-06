import { lightTapHaptic } from "../../platform/haptics";
import { ExternalStore } from "../../state/externalStore";
import { modifiersOf, type DesktopModifier } from "./desktopKeys";
import type { Point } from "./pointerMath";
import type { PointerMirror } from "./pointerMirror";
import type { MouseButton } from "./trackpadGesture";
import {
  NO_MODIFIERS,
  keyCommand,
  pointerCommand,
  scrollCommand,
  type DesktopKey,
  type DesktopModifiers,
} from "./viewerBridge";

/**
 * Modifiers held for the next input, shown on the accessory bar and read by
 * React as an external store. Each input consumes them.
 */
export class HeldModifiers extends ExternalStore<{
  held: ReadonlySet<DesktopModifier>;
}> {
  constructor() {
    super({ held: new Set() });
  }

  toggle(modifier: DesktopModifier): void {
    const next = new Set(this.getSnapshot().held);
    if (next.has(modifier)) next.delete(modifier);
    else next.add(modifier);
    this.set({ held: next });
  }

  /** The held modifiers for one input; none are held afterwards. */
  consume(): DesktopModifiers {
    const { held } = this.getSnapshot();
    if (held.size === 0) return NO_MODIFIERS;
    this.set({ held: new Set() });
    return modifiersOf(held);
  }
}

/** Sends scripts to the viewer page. */
export type Inject = (script: string) => void;

/** Presses a key `count` times with the held modifiers. */
export function sendKey(
  inject: Inject,
  modifiers: HeldModifiers,
  key: DesktopKey,
  count = 1,
): void {
  const held = modifiers.consume();
  for (let index = 0; index < count; index += 1) inject(keyCommand(key, held));
}

/**
 * Pointer input sent to the viewer page: moves and scrolls batched per frame,
 * clicks, and the left button held for drags.
 */
export class PointerInput {
  private buttons = 0;
  private dragModifiers: DesktopModifiers = NO_MODIFIERS;
  private pendingMove: Point | null = null;
  private pendingScroll: Point = { x: 0, y: 0 };
  private frame: number | null = null;

  constructor(
    private readonly inject: Inject,
    private readonly pointer: PointerMirror,
    private readonly modifiers: HeldModifiers,
  ) {}

  /** The trackpad moved the pointer to this framebuffer pixel. */
  readonly move = (x: number, y: number): void => {
    this.pointer.follow(x, y);
    this.pendingMove = { x, y };
    this.schedule();
  };

  readonly scroll = (deltaX: number, deltaY: number): void => {
    this.pendingScroll = {
      x: this.pendingScroll.x + deltaX,
      y: this.pendingScroll.y + deltaY,
    };
    this.schedule();
  };

  /** Clicks at the pointer (the trackpad gives its own haptic feedback). */
  readonly click = (button: MouseButton): void => {
    this.flush();
    const mask = button === "left" ? 1 : 2;
    const { x, y } = this.pointer;
    const held = this.modifiers.consume();
    this.inject(pointerCommand(x, y, mask, held));
    this.inject(pointerCommand(x, y, 0, held));
  };

  readonly setLeftButton = (down: boolean): void => {
    this.flush();
    if (down === (this.buttons === 1)) return;
    if (down) this.dragModifiers = this.modifiers.consume();
    this.buttons = down ? 1 : 0;
    this.inject(
      pointerCommand(
        this.pointer.x,
        this.pointer.y,
        this.buttons,
        this.dragModifiers,
      ),
    );
    if (!down) this.dragModifiers = NO_MODIFIERS;
  };

  /** A tap on the screen clicks at that pixel. */
  readonly tapAt = (x: number, y: number): void => {
    this.pointer.moveTo(x, y);
    this.pendingMove = { x, y };
    this.click("left");
    lightTapHaptic();
  };

  /** A drag must never outlive the panel's control of the desktop. */
  releaseButton(): void {
    if (!this.buttons) return;
    this.buttons = 0;
    this.inject(pointerCommand(this.pointer.x, this.pointer.y, 0));
  }

  dispose(): void {
    if (this.frame !== null) cancelAnimationFrame(this.frame);
    this.frame = null;
  }

  private schedule(): void {
    this.frame ??= requestAnimationFrame(() => {
      this.flush();
    });
  }

  private flush(): void {
    this.dispose();
    const move = this.pendingMove;
    this.pendingMove = null;
    if (move) {
      const held = this.buttons ? this.dragModifiers : NO_MODIFIERS;
      this.inject(pointerCommand(move.x, move.y, this.buttons, held));
    }
    const scroll = this.pendingScroll;
    if (!scroll.x && !scroll.y) return;
    this.pendingScroll = { x: 0, y: 0 };
    this.inject(
      scrollCommand({
        x: this.pointer.x,
        y: this.pointer.y,
        deltaX: scroll.x,
        deltaY: scroll.y,
      }),
    );
  }
}

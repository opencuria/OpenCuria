// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HeldModifiers, PointerInput, sendKey } from "./desktopInput";
import { DESKTOP_KEYS } from "./desktopKeys";
import { PointerMirror } from "./pointerMirror";

vi.mock("../../platform/haptics", () => ({ lightTapHaptic: vi.fn() }));

function parts() {
  const injected: string[] = [];
  const pointer = new PointerMirror(
    { pointerX: { set: vi.fn() }, pointerY: { set: vi.fn() } },
    { x: 10, y: 20 },
  );
  const modifiers = new HeldModifiers();
  const input = new PointerInput(
    (script) => injected.push(script),
    pointer,
    modifiers,
  );
  return { injected, pointer, modifiers, input };
}

beforeEach(() => {
  vi.useFakeTimers({
    toFake: ["requestAnimationFrame", "cancelAnimationFrame"],
  });
});

afterEach(() => {
  vi.useRealTimers();
});

describe("PointerInput", () => {
  it("batches moves and scrolls into one frame", () => {
    const { injected, input } = parts();
    input.move(30, 40);
    input.move(31, 41);
    input.scroll(0, 5);
    input.scroll(0, 7);
    expect(injected).toEqual([]);
    vi.advanceTimersToNextFrame();
    expect(injected).toEqual([
      expect.stringContaining(".pointer(31,41,0,"),
      expect.stringContaining(".scroll(31,41,0,12,"),
    ]);
  });

  it("clicks with the held modifiers once and drags with the left button", () => {
    const { injected, modifiers, input } = parts();
    modifiers.toggle("ctrl");
    input.click("right");
    expect(injected).toEqual([
      expect.stringContaining('.pointer(10,20,2,{"ctrl":true'),
      expect.stringContaining('.pointer(10,20,0,{"ctrl":true'),
    ]);
    expect(modifiers.getSnapshot().held.size).toBe(0);

    injected.length = 0;
    input.setLeftButton(true);
    input.setLeftButton(true);
    input.releaseButton();
    expect(injected).toEqual([
      expect.stringContaining(".pointer(10,20,1,"),
      expect.stringContaining(".pointer(10,20,0,"),
    ]);
  });

  it("taps at a pixel and presses keys with the held modifiers", () => {
    const { injected, modifiers, input, pointer } = parts();
    input.tapAt(100, 50);
    expect(pointer).toMatchObject({ x: 100, y: 50 });
    expect(injected.at(-1)).toContain(".pointer(100,50,0,");

    modifiers.toggle("shift");
    sendKey(
      (script) => injected.push(script),
      modifiers,
      DESKTOP_KEYS.enter,
      2,
    );
    // One input: both presses hold Shift, which is released afterwards.
    expect(injected.slice(-2)).toEqual([
      expect.stringContaining('"shift":true'),
      expect.stringContaining('"shift":true'),
    ]);
    expect(modifiers.getSnapshot().held.size).toBe(0);
  });
});

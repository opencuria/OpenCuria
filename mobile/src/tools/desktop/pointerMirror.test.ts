import { describe, expect, it, vi } from "vitest";
import { PointerMirror } from "./pointerMirror";

function cursor() {
  return { pointerX: { set: vi.fn() }, pointerY: { set: vi.fn() } };
}

describe("PointerMirror", () => {
  it("follows a cursor the trackpad already moved without writing it", () => {
    const native = cursor();
    const mirror = new PointerMirror(native, { x: 10, y: 20 });
    expect(mirror).toMatchObject({ x: 10, y: 20 });
    mirror.follow(30, 40);
    expect(mirror).toMatchObject({ x: 30, y: 40 });
    expect(native.pointerX.set).not.toHaveBeenCalled();
  });

  it("moves the native cursor along", () => {
    const native = cursor();
    const mirror = new PointerMirror(native, { x: 0, y: 0 });
    mirror.moveTo(7, 9);
    expect(mirror).toMatchObject({ x: 7, y: 9 });
    expect(native.pointerX.set).toHaveBeenCalledWith(7);
    expect(native.pointerY.set).toHaveBeenCalledWith(9);
  });

  it("keeps the pointer on a smaller framebuffer", () => {
    const native = cursor();
    const mirror = new PointerMirror(native, { x: 1900, y: 1000 });
    mirror.fit({ width: 1280, height: 720 });
    expect(mirror).toMatchObject({ x: 1279, y: 719 });
    expect(native.pointerY.set).toHaveBeenLastCalledWith(719);
    mirror.fit({ width: 3840, height: 2160 });
    expect(mirror).toMatchObject({ x: 1279, y: 719 });
  });
});

import { describe, expect, it } from "vitest";
import { desktopLayout, isFullscreen, type LayoutInput } from "./desktopLayout";

const fb = { width: 1280, height: 720 };

function layout(change: Partial<LayoutInput> = {}) {
  return desktopLayout({
    area: { width: 390, height: 700 },
    fb,
    insets: { top: 0, left: 0, right: 0 },
    landscape: false,
    fullscreen: false,
    keyboard: { open: false, height: 0 },
    bottomInset: 0,
    ...change,
  });
}

describe("desktopLayout", () => {
  it("puts the screen edge to edge in portrait while the trackpad fits below", () => {
    expect(layout()).toMatchObject({
      edgeToEdge: true,
      box: { width: 390, height: (390 * 720) / 1280 },
      trackpadMin: 140,
    });
  });

  it("frames the screen when the keyboard leaves too little room", () => {
    const framed = layout({
      area: { width: 390, height: 500 },
      keyboard: { open: true, height: 300 },
    });
    expect(framed.edgeToEdge).toBe(false);
    expect(framed.trackpadMin).toBe(96);
    expect(framed.bottom).toBe(300);
    expect(framed.box.width).toBeLessThan(390 - 24 + 1);
  });

  it("shares a landscape tablet body with the trackpad", () => {
    const wide = layout({
      area: { width: 1000, height: 700 },
      landscape: true,
    });
    expect(wide.edgeToEdge).toBe(false);
    expect(wide.box.width).toBeLessThanOrEqual((1000 - 24) * 0.62);
  });

  it("fills a phone turned sideways, clear of the notch", () => {
    const full = layout({
      area: { width: 844, height: 390 },
      landscape: true,
      fullscreen: true,
      insets: { top: 0, left: 47, right: 47 },
    });
    expect(full.box).toEqual({ width: 693, height: 390 });
  });

  it("goes full screen only on landscape phones that are shown", () => {
    expect(isFullscreen(true, { width: 844, height: 390 })).toBe(true);
    expect(isFullscreen(false, { width: 844, height: 390 })).toBe(false);
    expect(isFullscreen(true, { width: 1180, height: 820 })).toBe(false);
    expect(isFullscreen(true, { width: 390, height: 844 })).toBe(false);
  });
});

import { describe, expect, it } from "vitest";
import {
  NO_MODIFIERS,
  parseDesktopViewerMessage,
  scrollCommand,
} from "./viewerBridge";

const PNG = "data:image/png;base64,";

function message(value: unknown): string {
  return JSON.stringify(value);
}

describe("viewer page messages", () => {
  it.each(["connecting", "connected", "disconnecting", "disconnected"])(
    "accepts the viewer state %s",
    (state) => {
      expect(
        parseDesktopViewerMessage(message({ type: "state", state })),
      ).toEqual({ type: "state", state });
    },
  );

  it.each([
    ["an unknown state", { type: "state", state: "bogus" }],
    ["a state that is no string", { type: "state", state: 1 }],
    [
      "a framebuffer without width",
      { type: "framebuffer", width: 0, height: 1 },
    ],
    [
      "a framebuffer without height",
      { type: "framebuffer", width: 1, height: 0 },
    ],
    ["a negative framebuffer", { type: "framebuffer", width: -1, height: -1 }],
    [
      "a framebuffer size in words",
      { type: "framebuffer", width: "wide", height: 1 },
    ],
    [
      "a cursor image that is no string",
      { type: "cursor", image: 5, width: 1, height: 1 },
    ],
    [
      "a cursor without width",
      { type: "cursor", image: `${PNG}AA==`, width: 0, height: 1 },
    ],
    [
      "a cursor image above 200 kB",
      {
        type: "cursor",
        image: `${PNG}${"A".repeat(200_001 - PNG.length)}`,
        width: 1,
        height: 1,
      },
    ],
    ["a type that is no string", { type: 5 }],
    ["null", null],
    ["a bare string", "state"],
  ])("refuses %s", (_label, value) => {
    expect(parseDesktopViewerMessage(message(value))).toBeNull();
  });

  it("reads the framebuffer size", () => {
    expect(
      parseDesktopViewerMessage(
        message({ type: "framebuffer", width: 1, height: 1 }),
      ),
    ).toEqual({ type: "framebuffer", width: 1, height: 1 });
  });

  it("reads a hidden cursor and a cursor image of the largest size", () => {
    const image = `${PNG}${"A".repeat(200_000 - PNG.length)}`;

    expect(
      parseDesktopViewerMessage(message({ type: "cursor", image: null })),
    ).toEqual({
      type: "cursor",
      image: null,
    });
    expect(
      parseDesktopViewerMessage(
        message({
          type: "cursor",
          image,
          width: 8,
          height: 9,
          hotX: 5,
          hotY: "x",
        }),
      ),
    ).toEqual({ type: "cursor", image, width: 8, height: 9, hotX: 5, hotY: 0 });
  });
});

describe("viewer commands", () => {
  it("scrolls at the rounded pixel with no modifiers held", () => {
    expect(NO_MODIFIERS).toEqual({
      ctrl: false,
      alt: false,
      shift: false,
      meta: false,
    });
    expect(scrollCommand({ x: 1.4, y: 2.6, deltaX: 0, deltaY: -3.5 })).toBe(
      'window.__opencuriaDesktop&&window.__opencuriaDesktop.scroll(1,3,0,-3,{"ctrl":false,"alt":false,"shift":false,"meta":false});true;',
    );
  });
});

import { describe, expect, it } from "vitest";
import {
  FrameCadence,
  PointerTimeline,
  VISUAL_FRAME_INTERVAL_MS,
  appRecordingEvent,
  frameCovers,
  frameTexts,
  isPagePath,
  isWorkspacePath,
  pointerElement,
  recordingFramePath,
  visualRecordingInput,
  type PointerSample,
  type PointerTarget,
} from "../src/visualRecording";

/** Visible texts kept per frame (visualRecording.ts). */
const VISUAL_MAX_FRAME_TEXTS = 40;

/** Longest pause between two frames (visualRecording.ts). */
const VISUAL_MAX_FRAME_INTERVAL_MS = 30_000;

const ID = "8d4d1b3e-5a59-4f39-9d9c-0c3c8a1b2f10";
const frame = (index: number): PointerTarget => ({
  kind: "app",
  path: recordingFramePath(ID, index),
  width: 540,
  height: 1200,
});

describe("visual recordings", () => {
  it("captures often while something happens and ever less while idle", () => {
    // The pause after a capture: the base interval, doubled every five idle
    // seconds, never longer than the maximum.
    const pauseAfterIdle = (idle: number): number => {
      const idleCadence = new FrameCadence(0);
      idleCadence.captured(idle);
      let pause = 0;
      while (!idleCadence.due(idle + pause)) pause += 1;
      return pause;
    };
    expect(pauseAfterIdle(0)).toBe(VISUAL_FRAME_INTERVAL_MS);
    expect(pauseAfterIdle(5_000)).toBe(VISUAL_FRAME_INTERVAL_MS * 2);
    expect(pauseAfterIdle(10 * 60_000)).toBe(VISUAL_MAX_FRAME_INTERVAL_MS);
    const cadence = new FrameCadence(0);
    expect(cadence.due(0)).toBe(true);
    cadence.captured(0);
    expect(cadence.due(499)).toBe(false);
    expect(cadence.due(500)).toBe(true);
    cadence.captured(12_000);
    // Twelve idle seconds: two backoff steps.
    expect(cadence.due(13_999)).toBe(false);
    cadence.activity(13_000);
    expect(cadence.due(13_500)).toBe(true);
    cadence.captured(13_500);
    cadence.reset();
    expect(cadence.due(13_501)).toBe(true);
  });

  it("keeps presses and changes but drops idle and untargeted samples", () => {
    const timeline = new PointerTimeline(4);
    const at = (
      t_ms: number,
      event: PointerSample["event"],
      x: number | null,
      target: PointerTarget | null = frame(0),
    ): PointerSample => ({
      t_ms,
      event,
      x,
      y: x,
      target,
      mode: "use",
    });
    expect(timeline.add(at(0, "move", null, null))).toBe("skipped");
    expect(timeline.add(at(100, "down", 10))).toBe("added");
    expect(timeline.add(at(200, "move", 10))).toBe("skipped");
    expect(timeline.add(at(300, "move", 20))).toBe("added");
    expect(timeline.add(at(400, "up", 20))).toBe("added");
    expect(timeline.engaged).toBe(true);
    expect(timeline.add(at(500, "leave", null, null))).toBe("added");
    expect(timeline.add(at(600, "move", null, null))).toBe("skipped");
    expect(timeline.add(at(700, "down", 30))).toBe("full");
    expect(timeline.result().map((sample) => sample.t_ms)).toEqual([
      100, 300, 400, 500,
    ]);
  });

  it("bounds element descriptions, screen texts and app events", () => {
    expect(
      pointerElement({
        role: "button",
        text: `  Add\n item ${"x".repeat(300)}`,
        test_id: "add-button",
        interactive: true,
        bounds: [1.4, 2, 3, 4],
        label: 42,
      }),
    ).toEqual({
      role: "button",
      text: `Add item ${"x".repeat(111)}`,
      test_id: "add-button",
      interactive: true,
      bounds: [1, 2, 3, 4],
    });
    expect(pointerElement({ bounds: [-1, 0, 1, 1] })).toBeUndefined();
    expect(frameTexts(["Todos", "Todos", " ", 3, "Add"])).toEqual([
      "Todos",
      "Add",
    ]);
    expect(
      frameTexts(Array.from({ length: 99 }, (_, index) => `#${String(index)}`)),
    ).toHaveLength(VISUAL_MAX_FRAME_TEXTS);
    expect(
      appRecordingEvent({
        t_ms: 0,
        kind: "network",
        url: "http://api.opencuria.local:8080/a?token=s3cret&x=1#f",
      })?.url,
    ).toBe("http://api.opencuria.local:8080/a?token=…&x=…");
    expect(
      appRecordingEvent({
        t_ms: 12.6,
        kind: "network",
        method: "get",
        url: "http://api.opencuria.local/todos?key=1",
        status: 500,
        duration_ms: 120.2,
      }),
    ).toEqual({
      t_ms: 13,
      kind: "network",
      method: "GET",
      url: "http://api.opencuria.local/todos?key=…",
      status: 500,
      duration_ms: 120,
    });
    expect(
      appRecordingEvent({ t_ms: 1, kind: "log", message: " " }),
    ).toBeNull();
    expect(
      appRecordingEvent({ t_ms: -1, kind: "log", message: "x" }),
    ).toBeNull();
    expect(
      appRecordingEvent({ t_ms: 1, kind: "log", level: "warn", message: "Hi" }),
    ).toEqual({ t_ms: 1, kind: "log", level: "warn", message: "Hi" });
  });

  it("names only the known covers of a frame, in a fixed order", () => {
    expect(frameCovers(["system", "hologram", "keyboard", "system"])).toEqual([
      "keyboard",
      "system",
    ]);
    expect(frameCovers(undefined)).toEqual([]);
  });

  it("builds the manifest within the recording and keeps pointers on kept frames", () => {
    const input = visualRecordingInput({
      recordingId: ID,
      durationMs: 1_000.4,
      transcript: {
        text: "Make it green.",
        segments: [{ start_ms: 0, end_ms: 900, text: "Make it green." }],
        timing: "provider",
      },
      result: {
        pointers: [
          {
            t_ms: 500,
            event: "down",
            x: 1,
            y: 1,
            target: frame(1),
            mode: "point",
          },
          { t_ms: 20, event: "down", x: 1, y: 1, target: frame(0) },
          { t_ms: 2_000, event: "up", x: 1, y: 1, target: frame(0) },
          { t_ms: 30, event: "down", x: 1, y: 1, target: frame(7) },
        ],
        frames: [
          { t_ms: 400, path: frame(1).path, texts: ["Todos"] },
          { t_ms: 0, path: frame(0).path },
          { t_ms: 3_000, path: frame(2).path },
        ],
        events: [{ t_ms: 600, kind: "log", level: "info", message: "Added" }],
        app: { app_id: "a", name: "Todo Demo", platform: "android" },
      },
    });
    expect(input.duration_ms).toBe(1_000);
    expect(input.frames.map((item) => item.t_ms)).toEqual([0, 400]);
    expect(input.pointers.map((item) => item.t_ms)).toEqual([20, 500]);
    expect(input.events).toHaveLength(1);
    expect(input.app?.name).toBe("Todo Demo");
    expect(input.cleanup_warning).toBe("");
  });
});

describe("web preview recordings", () => {
  it("keeps pages with their texts, selectors and pointers without frames", () => {
    expect(
      appRecordingEvent({
        t_ms: 5,
        kind: "page",
        url: "/todos?token=abc#top",
        message: "My todos",
        texts: ["Todos", "Todos", "Add"],
      }),
    ).toEqual({
      t_ms: 5,
      kind: "page",
      url: "/todos?token=…",
      message: "My todos",
      texts: ["Todos", "Add"],
    });
    expect(
      appRecordingEvent({ t_ms: 5, kind: "page", url: "//evil.test/x" }),
    ).toBeNull();
    expect(pointerElement({ selector: ` [data-testid="add"] ` })).toEqual({
      selector: '[data-testid="add"]',
    });
    const page: PointerTarget = {
      kind: "page",
      path: "/todos",
      width: 1024,
      height: 700,
    };
    const input = visualRecordingInput({
      recordingId: ID,
      durationMs: 2_000,
      transcript: { text: "", segments: [], timing: "approximate" },
      result: {
        pointers: [{ t_ms: 10, event: "down", x: 3, y: 4, target: page }],
        frames: [],
        preview: { name: "web", url: "https://k3x7.preview.test/" },
      },
    });
    expect(input.pointers).toHaveLength(1);
    expect(input.preview?.name).toBe("web");
    expect(isPagePath("/a b")).toBe(true);
    expect(isPagePath("todos")).toBe(false);
    expect(isPagePath("/a\nb")).toBe(false);
    expect(isPagePath(null)).toBe(false);
  });
});

describe("visual geometry", () => {
  it("accepts only canonical workspace paths", () => {
    expect(isWorkspacePath("/workspace/src/app.ts")).toBe(true);
    expect(isWorkspacePath("/workspace/../etc/passwd")).toBe(false);
    expect(isWorkspacePath("/workspace/a//b")).toBe(false);
    expect(isWorkspacePath("/tmp/a.png")).toBe(false);
    expect(isWorkspacePath("/workspace/a\\b")).toBe(false);
    expect(isWorkspacePath(undefined)).toBe(false);
  });
});

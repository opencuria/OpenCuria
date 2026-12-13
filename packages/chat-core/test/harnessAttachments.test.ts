import { describe, expect, it } from "vitest";

import type { HarnessPart } from "../src/harness";
import { toolAttachments } from "../src/harnessAttachments";

/** The backend cap on tool attachments (media/limits.py). */
const TOOL_ATTACHMENT_MAX_COUNT = 2;

function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: "part-1",
    session_id: "session-1",
    type: "tool",
    state: "completed",
    title: "",
    output: "",
    ...overrides,
  };
}

const MEDIA = "/workspace/.opencuria/tool-media";

describe("toolAttachments", () => {
  it("keeps only file attachments with a mime and a workspace media path", () => {
    const part = makePart({
      meta: {
        attachments: [
          { type: "file", mime: "image/png", path: `${MEDIA}/a.png` },
          { type: "text", mime: "text/plain", path: `${MEDIA}/a.txt` },
          { type: "file", mime: "", path: `${MEDIA}/b.png` },
          {
            type: "file",
            mime: "image/png",
            url: "data:image/png;base64,iVBORw0KGgo=",
          },
          { type: "file", mime: "application/pdf", path: `${MEDIA}/c.pdf` },
          "broken",
          null,
        ],
      },
    });
    expect(toolAttachments(part)).toEqual([
      { type: "file", mime: "image/png", path: `${MEDIA}/a.png` },
      { type: "file", mime: "application/pdf", path: `${MEDIA}/c.pdf` },
    ]);
  });

  it("keeps canonical workspace media paths and rejects escapes", () => {
    const path = `${MEDIA}/abc.png`;
    const part = makePart({
      meta: {
        attachments: [
          { type: "file", mime: "image/png", path: "/workspace/../etc/passwd" },
          { type: "file", mime: "image/png", path: "relative.png" },
          { type: "file", mime: "image/png", path, filename: "cat.png" },
        ],
      },
    });
    expect(toolAttachments(part)).toEqual([
      { type: "file", mime: "image/png", path, filename: "cat.png" },
    ]);
  });

  it(`caps the result at ${String(TOOL_ATTACHMENT_MAX_COUNT)} entries like the backend`, () => {
    expect(TOOL_ATTACHMENT_MAX_COUNT).toBe(2);
    const part = makePart({
      meta: {
        attachments: [
          { type: "file", mime: "image/png", path: `${MEDIA}/1.png` },
          { type: "file", mime: "image/jpeg", path: `${MEDIA}/2.jpg` },
          { type: "file", mime: "application/pdf", path: `${MEDIA}/3.pdf` },
        ],
      },
    });
    const kept = toolAttachments(part);
    expect(kept).toHaveLength(2);
    expect(kept.map((entry) => entry.mime)).toEqual([
      "image/png",
      "image/jpeg",
    ]);
  });
});

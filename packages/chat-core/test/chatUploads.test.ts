import { describe, expect, it } from "vitest";

import {
  CHAT_UPLOAD_DIR,
  appendUploadMentions,
  sanitizeUploadFilename,
} from "@opencuria/chat-core/chatUploads";

/** Whether the prompt already references the path: appending it changes nothing. */
function mentioned(prompt: string, path: string): boolean {
  return appendUploadMentions(prompt, [path]) === prompt;
}

describe("chatUploads", () => {
  it("sanitizes upload filenames", () => {
    expect(sanitizeUploadFilename("my file (1).png")).toBe("my_file__1_.png");
    expect(sanitizeUploadFilename("a/b.txt")).toBe("a_b.txt");
    expect(sanitizeUploadFilename("")).toBe("upload");
    expect(sanitizeUploadFilename(".")).toBe("upload");
    expect(sanitizeUploadFilename("..")).toBe("upload");
    expect(sanitizeUploadFilename("  notes.md  ")).toBe("notes.md");
    // Only the whole name "." or ".." is refused, never a dotted name.
    expect(sanitizeUploadFilename("...")).toBe("...");
    expect(sanitizeUploadFilename("ü.txt")).toBe("_.txt");
  });

  it("never inserts the same @file: reference twice", () => {
    expect(mentioned("@file:/workspace/a.txt ", "/workspace/a.txt")).toBe(true);
    expect(mentioned("see @file:/workspace/a.txt", "/workspace/a.txt")).toBe(
      true,
    );
    expect(mentioned("@file:/workspace/a.txt", "/workspace/a.txt")).toBe(true);
    // Prefix paths must not count as a match.
    expect(mentioned("@file:/workspace/a.txt.bak ", "/workspace/a.txt")).toBe(
      false,
    );
    expect(mentioned("", "/workspace/a.txt")).toBe(false);
    const once = appendUploadMentions("", ["/workspace/a.txt"]);
    expect(appendUploadMentions(once, ["/workspace/a.txt"])).toBe(once);
    expect(
      appendUploadMentions(once, ["/workspace/a.txt", "/workspace/b.txt"]),
    ).toBe(`${once}\n@file:/workspace/b.txt `);
  });

  it("matches paths with regex characters literally", () => {
    const path = `${CHAT_UPLOAD_DIR}/a+b (1).txt`;
    expect(mentioned(`@file:${path}`, path)).toBe(true);
    expect(mentioned(`@file:${CHAT_UPLOAD_DIR}/aab (1).txt`, path)).toBe(false);
    // A mention glued to a word is not a mention.
    expect(mentioned(`x@file:${path}`, path)).toBe(false);
  });

  it("appends one space-separated block below the prompt", () => {
    expect(appendUploadMentions("Look", [])).toBe("Look");
    expect(appendUploadMentions("Look", ["/a", "/b"])).toBe(
      "Look\n@file:/a @file:/b ",
    );
  });
});

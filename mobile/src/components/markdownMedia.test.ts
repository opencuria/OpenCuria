import { describe, expect, it } from "vitest";
import {
  isSafeExternalUrl,
  splitMarkdownMedia,
  type MarkdownPiece,
} from "./markdownMedia";

/** Compact view: markdown text, or `[media:<path|uri>]`. */
function shape(markdown: string): string[] {
  return splitMarkdownMedia(markdown).map((piece: MarkdownPiece) =>
    piece.kind === "markdown"
      ? piece.text
      : `[${piece.media.kind}:${piece.media.path ?? piece.media.uri ?? ""}]`,
  );
}

function mediaPaths(markdown: string): string[] {
  return splitMarkdownMedia(markdown).flatMap((piece) =>
    piece.kind === "media" ? [piece.media.path ?? piece.media.uri ?? ""] : [],
  );
}

describe("isSafeExternalUrl", () => {
  it("only opens complete links without credentials or token parameters", () => {
    expect(isSafeExternalUrl("https://example.com/image?size=small")).toBe(
      true,
    );
    expect(isSafeExternalUrl("relative/path")).toBe(false);
    expect(isSafeExternalUrl("https://user@example.com/")).toBe(false);
    expect(isSafeExternalUrl("https://example.com/?access_token=example")).toBe(
      false,
    );
  });
});

describe("splitMarkdownMedia", () => {
  it("splits paragraphs at workspace images and keeps the prose", () => {
    expect(
      shape(
        "Here is the screenshot:\n\n![Result](/workspace/screenshots/result.png)\n\nDone.",
      ),
    ).toEqual([
      "Here is the screenshot:\n\n",
      "[image:/workspace/screenshots/result.png]",
      "\n\nDone.",
    ]);
    expect(
      shape("Before ![a](/workspace/a.png) and ![b](/workspace/b.png)"),
    ).toEqual([
      "Before ",
      "[image:/workspace/a.png]",
      "and ",
      "[image:/workspace/b.png]",
    ]);
  });

  it("finds images on continuation lines of ordered and nested list items", () => {
    expect(
      shape(
        "Results:\n\n1. Home page\n   ![Start](/workspace/screenshots/start.png)\n2. Login\n   ![Login](/workspace/screenshots/login.png)\n",
      ),
    ).toEqual([
      "Results:\n\n1. Home page\n   ",
      "[image:/workspace/screenshots/start.png]",
      "\n2. Login\n   ",
      "[image:/workspace/screenshots/login.png]",
    ]);
    expect(
      shape(
        "- Item\n  - Sub\n    ![n](/workspace/n.png)\n    Description\n- Next",
      ),
    ).toEqual([
      "- Item\n  - Sub\n    ",
      "[image:/workspace/n.png]",
      "\nDescription\n- Next",
    ]);
  });

  it("keeps tables intact and shows table images below them", () => {
    expect(
      shape(
        "| Before | After |\n|---|---|\n| ![alt](/workspace/a.png) | ![new](/workspace/b.png) |\n",
      ),
    ).toEqual([
      "| Before | After |\n|---|---|\n| alt | new |\n",
      "[image:/workspace/a.png]",
      "[image:/workspace/b.png]",
    ]);
  });

  it("renders HTML img tags that point into the workspace", () => {
    expect(
      shape(
        '<p align="center"><img src="/workspace/shot.png" width="400"></p>\n\nText',
      ),
    ).toEqual(["[image:/workspace/shot.png]", "Text"]);
    expect(shape("Inline <img alt='x' src=\"/workspace/i.png\"> text")).toEqual(
      ["Inline ", "[image:/workspace/i.png]", "text"],
    );
  });

  it("supports spaces, umlauts, relative and reference-style destinations", () => {
    // Destinations are URLs: decoded once into the file path the cache loads.
    expect(
      mediaPaths(
        '![s](</workspace/screenshots/Image 1.png>)\n\n![u](/workspace/plan-ä.png)\n\n![r](screenshots/rel.png)\n\n![ref][shot]\n\n![e](/workspace/a%20b.png)\n\n![p](/workspace/100%25%20done%231.png)\n\n<img src="/workspace/c d.png">\n\n[shot]: /workspace/ref.png',
      ),
    ).toEqual([
      "/workspace/screenshots/Image 1.png",
      "/workspace/plan-ä.png",
      "/workspace/screenshots/rel.png",
      "/workspace/ref.png",
      "/workspace/a b.png",
      "/workspace/100% done#1.png",
      "/workspace/c d.png",
    ]);
    for (const markdown of [
      "![](</workspace/Image 1.png>)",
      "![](/workspace/Image%201.png)",
    ]) {
      const [piece] = splitMarkdownMedia(markdown);
      expect(piece).toMatchObject({
        media: { path: "/workspace/Image 1.png", label: "Image 1.png" },
      });
    }
  });

  it("never treats code as media, even when it repeats a later image", () => {
    expect(shape("```md\n![x](/workspace/x.png)\n```")).toEqual([
      "```md\n![x](/workspace/x.png)\n```",
    ]);
    expect(
      shape("`![a](/workspace/a.png)` renders ![a](/workspace/a.png)"),
    ).toEqual([
      "`![a](/workspace/a.png)` renders ",
      "[image:/workspace/a.png]",
    ]);
  });

  it("shows alt text for unsupported or unsafe destinations", () => {
    expect(shape("![Report](/workspace/report.pdf)")).toEqual(["Report"]);
    expect(shape("![x](/etc/passwd)")).toEqual(["x"]);
    expect(shape("![x](javascript:alert(1))")).toEqual(["x"]);
    expect(shape("![remote](https://example.com/a.png)")).toEqual([
      "[image:https://example.com/a.png]",
    ]);
  });
});

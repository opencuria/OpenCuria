import { describe, expect, it } from "vitest";
import { splitMarkdownMedia, type MarkdownPiece } from "./markdownMedia";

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

describe("splitMarkdownMedia", () => {
  it("splits paragraphs at workspace images and keeps the prose", () => {
    expect(
      shape(
        "Hier ist der Screenshot:\n\n![Ergebnis](/workspace/screenshots/result.png)\n\nFertig.",
      ),
    ).toEqual([
      "Hier ist der Screenshot:\n\n",
      "[image:/workspace/screenshots/result.png]",
      "\n\nFertig.",
    ]);
    expect(
      shape("Vorher ![a](/workspace/a.png) und ![b](/workspace/b.png)"),
    ).toEqual([
      "Vorher ",
      "[image:/workspace/a.png]",
      "und ",
      "[image:/workspace/b.png]",
    ]);
  });

  it("finds images on continuation lines of ordered and nested list items", () => {
    expect(
      shape(
        "Ergebnisse:\n\n1. Startseite\n   ![Start](/workspace/screenshots/start.png)\n2. Login\n   ![Login](/workspace/screenshots/login.png)\n",
      ),
    ).toEqual([
      "Ergebnisse:\n\n1. Startseite\n   ",
      "[image:/workspace/screenshots/start.png]",
      "\n2. Login\n   ",
      "[image:/workspace/screenshots/login.png]",
    ]);
    expect(
      shape(
        "- Item\n  - Sub\n    ![n](/workspace/n.png)\n    Beschreibung\n- Next",
      ),
    ).toEqual([
      "- Item\n  - Sub\n    ",
      "[image:/workspace/n.png]",
      "\nBeschreibung\n- Next",
    ]);
  });

  it("keeps tables intact and shows table images below them", () => {
    expect(
      shape(
        "| Vorher | Nachher |\n|---|---|\n| ![alt](/workspace/a.png) | ![neu](/workspace/b.png) |\n",
      ),
    ).toEqual([
      "| Vorher | Nachher |\n|---|---|\n| alt | neu |\n",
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
        '![s](</workspace/screenshots/Bild 1.png>)\n\n![u](/workspace/übersicht.png)\n\n![r](screenshots/rel.png)\n\n![ref][shot]\n\n![e](/workspace/a%20b.png)\n\n![p](/workspace/100%25%20done%231.png)\n\n<img src="/workspace/c d.png">\n\n[shot]: /workspace/ref.png',
      ),
    ).toEqual([
      "/workspace/screenshots/Bild 1.png",
      "/workspace/übersicht.png",
      "/workspace/screenshots/rel.png",
      "/workspace/ref.png",
      "/workspace/a b.png",
      "/workspace/100% done#1.png",
      "/workspace/c d.png",
    ]);
    for (const markdown of [
      "![](</workspace/Bild 1.png>)",
      "![](/workspace/Bild%201.png)",
    ]) {
      const [piece] = splitMarkdownMedia(markdown);
      expect(piece).toMatchObject({
        media: { path: "/workspace/Bild 1.png", label: "Bild 1.png" },
      });
    }
  });

  it("never treats code as media, even when it repeats a later image", () => {
    expect(shape("```md\n![x](/workspace/x.png)\n```")).toEqual([
      "```md\n![x](/workspace/x.png)\n```",
    ]);
    expect(
      shape("`![a](/workspace/a.png)` ergibt ![a](/workspace/a.png)"),
    ).toEqual(["`![a](/workspace/a.png)` ergibt ", "[image:/workspace/a.png]"]);
  });

  it("shows alt text for unsupported or unsafe destinations", () => {
    expect(shape("![Bericht](/workspace/report.pdf)")).toEqual(["Bericht"]);
    expect(shape("![x](/etc/passwd)")).toEqual(["x"]);
    expect(shape("![x](javascript:alert(1))")).toEqual(["x"]);
    expect(shape("![remote](https://example.com/a.png)")).toEqual([
      "[image:https://example.com/a.png]",
    ]);
  });
});

import { describe, expect, it, vi } from "vitest";
import { buildWorkspaceFileLink } from "@opencuria/chat-core/workspaceFiles.fixtures";
import type { OpenCuriaClient } from "@opencuria/client/client";
import {
  defaultMode,
  immediateContent,
  loadContent,
  previewable,
  textView,
  type ViewerMedia,
} from "./fileViewerContent";

type ReadBytes = OpenCuriaClient["files"]["readBytes"];

function source(bytes: Uint8Array | Error, media: ViewerMedia | null = null) {
  const readBytes = vi.fn<ReadBytes>(() =>
    bytes instanceof Error
      ? Promise.reject(bytes)
      : Promise.resolve({
          link: buildWorkspaceFileLink({ size: bytes.length }),
          bytes,
          truncated: false,
        }),
  );
  return { client: { files: { readBytes } }, workspaceId: "ws", media };
}

function media(overrides: Partial<ViewerMedia> = {}) {
  const release = vi.fn();
  const viewer: ViewerMedia = {
    resolvePinned: vi.fn(() =>
      Promise.resolve({ uri: "file:///cache/pic", release }),
    ),
    describe: vi.fn((path: string) =>
      Promise.resolve(buildWorkspaceFileLink({ path })),
    ),
    openFile: vi.fn<ViewerMedia["openFile"]>(() =>
      Promise.resolve({
        uri: "file:///cache/doc.pdf",
        mimeType: "application/pdf",
        name: "doc.pdf",
        kind: "binary",
      }),
    ),
    ...overrides,
  };
  return { viewer, release };
}

describe("modes", () => {
  it("previews documents and media and shows other text as source", () => {
    expect(previewable("/w/README.md")).toBe(true);
    expect(previewable("/w/data.csv")).toBe(true);
    expect(previewable("/w/logo.svg")).toBe(true);
    expect(previewable("/w/photo.png")).toBe(true);
    expect(previewable("/w/index.ts")).toBe(false);
    expect(defaultMode("/w/clip.mp4")).toBe("preview");
    expect(defaultMode("/w/paper.pdf")).toBe("preview");
    expect(defaultMode("/w/index.ts")).toBe("source");
  });

  it("shows a text file as markdown, table, picture or source", () => {
    expect(textView("/w/README.md", "preview")).toBe("markdown");
    expect(textView("/w/data.tsv", "preview")).toBe("table");
    expect(textView("/w/logo.svg", "preview")).toBe("svg");
    expect(textView("/w/index.ts", "preview")).toBe("source");
    expect(textView("/w/README.md", "source")).toBe("source");
  });
});

describe("immediateContent", () => {
  it("asks for a connected workspace for media and documents", () => {
    expect(immediateContent("/w/photo.png", null, true)).toEqual({
      phase: "error",
      message: "Media need a connected workspace.",
    });
    expect(immediateContent("/w/paper.pdf", null, true)).toEqual({
      phase: "error",
      message: "Documents need a connected workspace.",
      shareable: true,
    });
  });

  it("explains that this app version cannot preview PDFs", () => {
    expect(immediateContent("/w/paper.pdf", media().viewer, false)).toEqual({
      phase: "error",
      message: "This app version can't preview PDFs.",
      shareable: true,
    });
  });

  it("loads everything else", () => {
    const viewer = media().viewer;
    expect(immediateContent("/w/paper.pdf", viewer, true)).toBeNull();
    expect(immediateContent("/w/photo.png", viewer, false)).toBeNull();
    expect(immediateContent("/w/index.ts", null, false)).toBeNull();
  });
});

describe("loadContent", () => {
  it("pins a picture or video until it is released", async () => {
    const { viewer, release } = media();
    const picture = await loadContent(
      "/w/photo.png",
      source(new Uint8Array(), viewer),
    );
    expect(picture.content).toEqual({
      phase: "image",
      uri: "file:///cache/pic",
    });
    expect(release).not.toHaveBeenCalled();
    picture.release?.();
    expect(release).toHaveBeenCalledTimes(1);
    const clip = await loadContent(
      "/w/clip.mov",
      source(new Uint8Array(), viewer),
    );
    expect(clip.content).toMatchObject({ phase: "video" });
  });

  it("reports media and PDFs that could not load", async () => {
    const { viewer } = media({
      resolvePinned: vi.fn(() => Promise.reject(new Error("Gone"))),
      openFile: vi.fn(() => Promise.reject(new Error(""))),
    });
    expect(
      (await loadContent("/w/photo.png", source(new Uint8Array(), viewer)))
        .content,
    ).toEqual({ phase: "error", message: "Gone" });
    expect(
      (await loadContent("/w/paper.pdf", source(new Uint8Array(), viewer)))
        .content,
    ).toEqual({ phase: "error", message: "Could not load the PDF" });
  });

  it("opens a PDF file", async () => {
    const { viewer } = media();
    const pdf = await loadContent(
      "/w/paper.pdf",
      source(new Uint8Array(), viewer),
    );
    expect(pdf).toEqual({
      content: { phase: "pdf", uri: "file:///cache/doc.pdf" },
    });
  });

  it("reads text, also of media without a connected workspace", async () => {
    const text = await loadContent(
      "/w/notes.txt",
      source(new TextEncoder().encode("hello")),
    );
    expect(text.content).toMatchObject({
      phase: "text",
      file: { text: "hello" },
    });
    expect(text.release).toBeUndefined();
  });

  it("offers to share a binary file and reports a failed read", async () => {
    const binary = await loadContent(
      "/w/blob.bin",
      source(new Uint8Array([0, 1, 2, 0, 255])),
    );
    expect(binary.content).toEqual({
      phase: "error",
      message: "This file can't be shown as text.",
      shareable: true,
    });
    const failed = await loadContent("/w/a.txt", source(new Error("")));
    expect(failed.content).toEqual({
      phase: "error",
      message: "Could not read the file",
      shareable: false,
    });
  });
});

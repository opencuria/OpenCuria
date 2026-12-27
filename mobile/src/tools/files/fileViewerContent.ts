import type { OpenCuriaClient } from "@opencuria/client/client";
import type { MediaCache } from "../../platform/media";
import { errorMessage } from "@opencuria/client/failures";
import {
  BinaryFileError,
  delimiterFor,
  isImagePath,
  isMarkdownPath,
  isPdfPath,
  isSvgPath,
  isVideoPath,
  readWorkspaceText,
  type WorkspaceText,
} from "./fileContent";

export type Mode = "preview" | "source";

/** What the viewer shows of a file. */
export type Content =
  | { phase: "loading" }
  | { phase: "error"; message: string; shareable?: boolean }
  | { phase: "text"; file: WorkspaceText }
  | { phase: "image" | "video" | "pdf"; uri: string };

/** The media cache parts the viewer uses. */
export type ViewerMedia = Pick<
  MediaCache,
  "resolvePinned" | "describe" | "openFile"
>;

/** Where a file's content comes from. */
export interface ContentSource {
  client: { files: Pick<OpenCuriaClient["files"], "readBytes"> };
  workspaceId: string;
  media: ViewerMedia | null;
}

/** A loaded content and how to let go of what it pinned. */
interface Loaded {
  content: Content;
  release?: () => void;
}

export const LOADING: Content = { phase: "loading" };

/** Files with a rendered preview besides their source. */
export function previewable(path: string): boolean {
  return (
    isMarkdownPath(path) ||
    delimiterFor(path) !== null ||
    isSvgPath(path) ||
    isImagePath(path)
  );
}

/** Media and documents open as previews; other text files as source. */
export function defaultMode(path: string): Mode {
  return previewable(path) || isVideoPath(path) || isPdfPath(path)
    ? "preview"
    : "source";
}

/** How a text file shows in a mode. */
export function textView(
  path: string,
  mode: Mode,
): "markdown" | "table" | "svg" | "source" {
  if (mode !== "preview") return "source";
  if (isMarkdownPath(path)) return "markdown";
  if (delimiterFor(path)) return "table";
  return isSvgPath(path) ? "svg" : "source";
}

function failure(
  error: unknown,
  fallback: string,
): Extract<Content, { phase: "error" }> {
  return { phase: "error", message: errorMessage(error, fallback) };
}

/**
 * What shows at once without loading: media and documents need a connected
 * workspace, PDFs a native document view (`pdfView`).
 */
export function immediateContent(
  path: string,
  media: ViewerMedia | null,
  pdfView: boolean,
): Content | null {
  if ((isImagePath(path) || isVideoPath(path)) && !media)
    return { phase: "error", message: "Media need a connected workspace." };
  if (isPdfPath(path) && (!media || !pdfView))
    return {
      phase: "error",
      message: media
        ? "This app version can't preview PDFs."
        : "Documents need a connected workspace.",
      shareable: true,
    };
  return null;
}

/** A picture or video, pinned in the media cache until released. */
async function loadMedia(path: string, media: ViewerMedia): Promise<Loaded> {
  try {
    const pinned = await media.resolvePinned(path);
    return {
      content: {
        phase: isVideoPath(path) ? "video" : "image",
        uri: pinned.uri,
      },
      release: () => {
        pinned.release();
      },
    };
  } catch (error) {
    return { content: failure(error, "Could not load the media") };
  }
}

async function loadPdf(path: string, media: ViewerMedia): Promise<Loaded> {
  try {
    const opened = await media.openFile(path);
    return { content: { phase: "pdf", uri: opened.uri } };
  } catch (error) {
    return { content: failure(error, "Could not load the PDF") };
  }
}

async function loadText(
  path: string,
  { client, workspaceId }: ContentSource,
): Promise<Loaded> {
  try {
    const file = await readWorkspaceText(client, workspaceId, path);
    return { content: { phase: "text", file } };
  } catch (error) {
    if (error instanceof BinaryFileError)
      return {
        content: {
          phase: "error",
          message: "This file can't be shown as text.",
          shareable: true,
        },
      };
    return {
      content: {
        ...failure(error, "Could not read the file"),
        shareable: false,
      },
    };
  }
}

/** Loads a file's content; a failure is content too (it never rejects). */
export function loadContent(
  path: string,
  source: ContentSource,
): Promise<Loaded> {
  const { media } = source;
  if (media && (isImagePath(path) || isVideoPath(path)))
    return loadMedia(path, media);
  if (media && isPdfPath(path)) return loadPdf(path, media);
  return loadText(path, source);
}

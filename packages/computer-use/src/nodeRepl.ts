/**
 * What the kernel's `nodeRepl.emitImage` and `nodeRepl.readFile` accept:
 * images in the forms agent code has them, and files under the workspace
 * roots.
 */
import { readFile, realpath, stat } from "node:fs/promises";
import path from "node:path";
import type { ImageContent } from "@modelcontextprotocol/sdk/types.js";

const IMAGE_INPUT =
  "emitImage expects a data URL, file URL, image bytes, or { bytes, mimeType }.";
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"];

const DATA_URL =
  /^data:(image\/(?:png|jpeg|webp));base64,([A-Za-z0-9+/]*={0,2})$/;

/**
 * A declared image type; null and undefined leave it to the bytes, anything
 * but a string names no supported type.
 */
function declaredType(value: unknown): string | undefined {
  if (value === undefined || value === null) return undefined;
  return typeof value === "string" ? value : "";
}

/** Image bytes and their type from the forms emitImage accepts. */
async function imageInput(
  value: unknown,
): Promise<{ bytes: unknown; mimeType: string | undefined }> {
  const { bytes, mimeType } =
    typeof value === "object" && value !== null && "bytes" in value
      ? {
          bytes: value.bytes,
          mimeType: declaredType(
            "mimeType" in value ? value.mimeType : undefined,
          ),
        }
      : { bytes: value, mimeType: undefined };
  if (typeof bytes !== "string") return { bytes, mimeType };
  if (bytes.startsWith("file:"))
    return { bytes: await readFile(new URL(bytes)), mimeType };
  const match = DATA_URL.exec(bytes);
  if (!match) throw new Error(IMAGE_INPUT);
  return { bytes: Buffer.from(match[2] ?? "", "base64"), mimeType: match[1] };
}

/** An image's type from its leading bytes. */
function sniffedType(data: Buffer): string | undefined {
  if (data.subarray(0, 4).toString("hex") === "89504e47") return "image/png";
  if (data.subarray(0, 3).toString("hex") === "ffd8ff") return "image/jpeg";
  const webp =
    data.subarray(0, 4).toString() === "RIFF" &&
    data.subarray(8, 12).toString() === "WEBP";
  return webp ? "image/webp" : undefined;
}

/**
 * The image block an emitImage input shows: a data URL, a file URL, image
 * bytes or `{ bytes, mimeType }`; other inputs and image types throw.
 */
export async function imageContent(value: unknown): Promise<ImageContent> {
  const input = await imageInput(value);
  if (!(input.bytes instanceof Uint8Array)) throw new Error(IMAGE_INPUT);
  const data = Buffer.from(input.bytes);
  const mimeType = input.mimeType ?? sniffedType(data);
  if (!mimeType || !IMAGE_TYPES.includes(mimeType))
    throw new Error("Unsupported image format.");
  return {
    type: "image",
    mimeType,
    data: data.toString("base64"),
    _meta: { "codex/imageDetail": "original" },
  };
}

const FILE_ROOTS = [...new Set(["/workspace", "/tmp", process.cwd()])];
const MAX_FILE_BYTES = 32 * 1024 * 1024;

/** Read workspace files (texts, data for forms) without leaving the REPL. */
export async function readWorkspaceFile(
  file: unknown,
  options: { encoding?: BufferEncoding | null } = {},
): Promise<string | Uint8Array> {
  if (typeof file !== "string" || !file)
    throw new Error("readFile expects a file path.");
  const resolved = await realpath(path.resolve(process.cwd(), file));
  if (
    !FILE_ROOTS.some(
      (root) =>
        resolved === root ||
        resolved.startsWith(root.endsWith("/") ? root : `${root}/`),
    )
  ) {
    throw new Error(`readFile is limited to ${FILE_ROOTS.join(", ")}.`);
  }
  const info = await stat(resolved);
  if (!info.isFile()) throw new Error(`${file} is not a regular file.`);
  if (info.size > MAX_FILE_BYTES) throw new Error(`${file} exceeds 32 MiB.`);
  const data = await readFile(resolved);
  return options.encoding === null
    ? new Uint8Array(data)
    : data.toString(options.encoding ?? "utf8");
}

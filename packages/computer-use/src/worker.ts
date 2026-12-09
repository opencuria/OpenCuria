import inspector from "node:inspector";
import { AsyncLocalStorage } from "node:async_hooks";
import { format, inspect } from "node:util";
import { readFile, realpath, stat } from "node:fs/promises";
import path from "node:path";
import type { ContentBlock } from "@modelcontextprotocol/sdk/types.js";
import { createCua } from "./api.js";
import {
  isRecord,
  type NativeArgs,
  type NativeReply,
  type SupervisorMessage,
  type WorkerEvent,
  type WorkerRequest,
} from "./protocol.js";

const session = new inspector.Session();
session.connect();
let current: WorkerRequest | undefined;
const execution = new AsyncLocalStorage<string>();
let requestId = 0;
const pending = new Map<
  number,
  { resolve: (value: NativeReply) => void; reject: (error: Error) => void }
>();

function send(event: WorkerEvent): void {
  if (process.connected) process.send?.(event);
}

function emit(content: ContentBlock, name?: string): void {
  if (!current || execution.getStore() !== current.id)
    throw new Error("No active JavaScript execution");
  send({ type: "content", id: current.id, content, name });
}

async function native(op: string, args: NativeArgs = {}): Promise<NativeReply> {
  if (!current || execution.getStore() !== current.id)
    throw new Error("CUA operation outside an active js call");
  const id = ++requestId;
  const promise = new Promise<NativeReply>((resolve, reject) => {
    pending.set(id, { resolve, reject });
  });
  send({
    type: "native",
    id: current.id,
    requestId: id,
    request: { op, args },
  });
  return await promise;
}

let pendingConsoleNewline = false;
const write = (value: unknown, name?: string): void => {
  if (pendingConsoleNewline) {
    emit({ type: "text", text: "\n" });
    pendingConsoleNewline = false;
  }
  emit(
    { type: "text", text: typeof value === "string" ? value : inspect(value) },
    name,
  );
};
const consoleLine = (...values: unknown[]): void => {
  write(format(...values));
  pendingConsoleNewline = true;
};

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

const emitImage = async (value: unknown): Promise<void> => {
  const input = await imageInput(value);
  if (!(input.bytes instanceof Uint8Array)) throw new Error(IMAGE_INPUT);
  const data = Buffer.from(input.bytes);
  const mimeType = input.mimeType ?? sniffedType(data);
  if (!mimeType || !IMAGE_TYPES.includes(mimeType))
    throw new Error("Unsupported image format.");
  emit({
    type: "image",
    mimeType,
    data: data.toString("base64"),
    _meta: { "codex/imageDetail": "original" },
  });
};
const FILE_ROOTS = [...new Set(["/workspace", "/tmp", process.cwd()])];
const MAX_FILE_BYTES = 32 * 1024 * 1024;
/** Read workspace files (texts, data for forms) without leaving the REPL. */
async function readWorkspaceFile(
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
const cua = createCua(
  native,
  write,
  emitImage,
  () => current?.context.request_meta,
);
Object.assign(globalThis, {
  cua,
  nodeRepl: Object.freeze({
    write,
    emitImage,
    readFile: readWorkspaceFile,
    get requestMeta() {
      return current?.context.request_meta;
    },
  }),
  console: Object.freeze({
    log: consoleLine,
    info: consoleLine,
    debug: consoleLine,
    error: consoleLine,
    warn: consoleLine,
    dir: (value: unknown) => {
      consoleLine(inspect(value));
    },
  }),
});

/** The position of an unexpected token, as the reference runtime reports it. */
function syntaxPosition(
  details: inspector.Runtime.ExceptionDetails,
  message: string,
): string {
  const token = /^Unexpected token '(.*)'$/.exec(message)?.[1];
  if (token === undefined) return message;
  const line = String(details.lineNumber + 1);
  const column = details.columnNumber;
  return `[${line}:${String(column)}-${line}:${String(column + token.length)}]: Unexpected token: '${token}'`;
}

function exceptionMessage(details: inspector.Runtime.ExceptionDetails): string {
  const description = details.exception?.description ?? details.text;
  const message = (description.split("\n    at ")[0] ?? "").replace(
    /^(?:Uncaught )?(?:\w*Error): /,
    "",
  );
  if (details.exception?.className !== "SyntaxError") return message;
  return `${syntaxPosition(details, message)} — nothing from this call ran, so none of its declarations exist. Fix the syntax and resend the whole call.`;
}

function isExceptionDetails(
  value: unknown,
): value is inspector.Runtime.ExceptionDetails {
  return (
    isRecord(value) &&
    typeof value["text"] === "string" &&
    typeof value["lineNumber"] === "number" &&
    typeof value["columnNumber"] === "number"
  );
}

/**
 * Why an evaluation failed: its exception, else the inspector's error. V8
 * ends an evaluation past its timeout with a bare inspector error ("Internal
 * error"); the done event tells the supervisor that it timed out.
 */
function failureOf(
  error: Error | null,
  result: object | undefined,
  timedOut: boolean,
): string | undefined {
  const details = isRecord(result) ? result["exceptionDetails"] : undefined;
  if (isExceptionDetails(details)) return exceptionMessage(details);
  return error && timedOut ? "JavaScript execution timed out" : error?.message;
}

function finish(
  objectGroup: string,
  error: string | undefined,
  timedOut: boolean,
): void {
  let failure = error;
  if (pending.size && !failure)
    failure = "Await every CUA operation before js returns.";
  const id = current?.id;
  current = undefined;
  for (const entry of pending.values())
    entry.reject(new Error("JavaScript execution ended"));
  pending.clear();
  session.post("Runtime.releaseObjectGroup", { objectGroup });
  session.post("Runtime.discardConsoleEntries");
  send({ type: "done", id, error: failure, timedOut });
}

function run(request: WorkerRequest): void {
  current = request;
  pendingConsoleNewline = false;
  const startedAt = performance.now();
  execution.run(request.id, () => {
    session.post(
      "Runtime.evaluate",
      {
        expression: request.code,
        replMode: true,
        awaitPromise: true,
        timeout: request.timeout,
        objectGroup: request.id,
      },
      // replMode and timeout are V8 options the Node typings lack, so the
      // untyped overload answers; the reply is narrowed below.
      (error, result) => {
        const timedOut =
          error !== null && performance.now() - startedAt >= request.timeout;
        finish(request.id, failureOf(error, result, timedOut), timedOut);
      },
    );
  });
}

process.on("message", (message: SupervisorMessage) => {
  if (message.type === "native_result") {
    const entry = pending.get(message.requestId);
    if (!entry) return;
    pending.delete(message.requestId);
    if ("error" in message) entry.reject(new Error(message.error));
    else entry.resolve(message.value);
    return;
  }
  if (!current) run(message);
});

/**
 * A promise the agent's code leaves rejected (an unawaited call that fails)
 * is reported on the running call's output, as Node's REPL reports it; it
 * does not end the worker, so the session's state stays. Between calls there
 * is no output to report it on.
 */
process.on("unhandledRejection", (reason: unknown) => {
  if (!current) return;
  const prefix = pendingConsoleNewline ? "\n" : "";
  pendingConsoleNewline = false;
  const description =
    reason instanceof Error
      ? `${reason.name}: ${reason.message}`
      : inspect(reason);
  send({
    type: "content",
    id: current.id,
    content: {
      type: "text",
      text: `${prefix}Uncaught (in promise) ${description}\n`,
    },
  });
});

process.on("disconnect", () => process.exit(0));

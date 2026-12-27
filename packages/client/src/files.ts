import type { components } from "@opencuria/chat-core/generated/openapi";
import type { ApiClient, FetchLike } from "./api";
import { ApiRequestError, isUnanswered } from "./api";
import { REPEAT_UPLOAD, repeatRequest } from "./repeat";
import { isRecord } from "@opencuria/chat-core/records";
import { nonEmpty } from "@opencuria/chat-core/text";
import {
  FILE_TRANSFER_MAX_BYTES,
  fileTransferLimitMessage,
  type WorkspaceFileKind,
  type WorkspaceFileLink,
} from "@opencuria/chat-core/workspaceFiles";

/** A refused or failed workspace file transfer with a machine-readable code. */
export class FileTransferError extends Error {
  readonly code: string;
  /** HTTP status of the server's refusal; none when it did not answer. */
  readonly status: number | undefined;
  constructor(message: string, code = "file_transfer_error", status?: number) {
    super(message);
    this.name = "FileTransferError";
    this.code = code;
    this.status = status;
  }
}

/** Paths per link request (backend `MAX_LINK_PATHS`). */
const LINK_BATCH_MAX = 100;
/** Links are renewed this long before they expire. */
const LINK_RENEW_MARGIN_SECONDS = 5 * 60;

const LINK_ERRORS: Record<string, string> = {
  file_not_found: "The file does not exist.",
  invalid_path: "The path is invalid.",
  file_unreadable: "The file cannot be read.",
  unsupported_file: "This file type cannot be opened.",
};

/** Signed links as `files/links/` and `git/file-link/` return them. */
export type RawWorkspaceFileLinks = components["schemas"]["FileLinksOut"];

/** The refusal behind a link's `error` code. */
export function fileLinkError(code: string): FileTransferError {
  return new FileTransferError(LINK_ERRORS[code] ?? code, code);
}

const FILE_KINDS: readonly WorkspaceFileKind[] = [
  "image",
  "video",
  "audio",
  "pdf",
  "text",
  "binary",
];

/** The viewer kind of a link; kinds this client does not know open as binary. */
function fileKind(kind: string | null | undefined): WorkspaceFileKind {
  return FILE_KINDS.find((known) => known === kind) ?? "binary";
}

/** One server link with absolute URLs (`baseUrl` is the API base URL). */
export function workspaceFileLink(
  entry: RawWorkspaceFileLinks["files"][number],
  expiresAt: number,
  baseUrl: string,
): WorkspaceFileLink {
  const absolute = (url: string) => (url ? `${baseUrl}${url}` : "");
  return {
    path: entry.path,
    name: entry.name,
    type: entry.type === "directory" ? "directory" : "file",
    size: entry.size,
    modifiedAt: entry.modified_at,
    kind: fileKind(entry.kind),
    mimeType: entry.mime_type,
    contentUrl: absolute(entry.content_url),
    downloadUrl: absolute(entry.download_url),
    thumbnailUrl: absolute(entry.thumbnail_url),
    ...(entry.object_id ? { objectId: entry.object_id } : {}),
    expiresAt,
  };
}

/** How the server answered the bytes of an upload. */
export interface UploadAnswer {
  status: number;
  body: string;
}

/** The workspace file an upload created. */
export interface WorkspaceFileUploadResult {
  path: string;
  size: number;
}

/**
 * `conflict: "rename"` (default) keeps existing files as `name_1.ext`, the same
 * file sent again as one; `replace` overwrites.
 */
export type WorkspaceFileUploadInput = components["schemas"]["FileUploadIn"];

/** Bytes from the start of a file (a `Range` request). */
interface WorkspaceFileBytes {
  link: WorkspaceFileLink;
  bytes: Uint8Array;
  /** True when the file is longer than the bytes returned. */
  truncated: boolean;
}

interface Pending {
  path: string;
  resolve: (link: WorkspaceFileLink) => void;
  reject: (error: Error) => void;
}

function nowSeconds(): number {
  return Math.floor(Date.now() / 1000);
}

function toError(error: unknown, fallback: string): Error {
  if (error instanceof FileTransferError) return error;
  if (error instanceof ApiRequestError)
    return new FileTransferError(
      error.message || fallback,
      error.code || "error",
      error.status,
    );
  if (error instanceof Error && error.name === "AbortError") return error;
  if (isUnanswered(error)) return new FileTransferError(fallback, "network");
  return new FileTransferError(
    error instanceof Error && error.message ? error.message : fallback,
  );
}

function abortError(signal: AbortSignal): Error {
  const reason: unknown = signal.reason;
  if (reason instanceof Error) return reason;
  const error = new Error("The operation was aborted.");
  error.name = "AbortError";
  return error;
}

/** Settle with the caller's abort without cancelling a shared request. */
function withSignal<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(abortError(signal));
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => {
      reject(abortError(signal));
    };
    signal.addEventListener("abort", onAbort, { once: true });
    promise.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (error: unknown) => {
        signal.removeEventListener("abort", onAbort);
        reject(toError(error, "The request failed."));
      },
    );
  });
}

/** Callers waiting for the same path, grouped. */
function groupByPath(items: Pending[]): Map<string, Pending[]> {
  const byPath = new Map<string, Pending[]>();
  for (const item of items) {
    const list = byPath.get(item.path) ?? [];
    list.push(item);
    byPath.set(item.path, list);
  }
  return byPath;
}

/** One request standing for every caller waiting on the same path. */
function joinedRequest(path: string, waiting: Pending[]): Pending {
  return {
    path,
    resolve: (link) => {
      for (const item of waiting) item.resolve(link);
    },
    reject: (error) => {
      for (const item of waiting) item.reject(error);
    },
  };
}

/** Codes of a transfer that broke off, or that the workspace could not take yet. */
const INTERRUPTIONS: ReadonlySet<string> = new Set([
  "network",
  "http_502",
  "http_503",
  "http_504",
  "runner_offline",
  "workspace_unavailable",
  "workspace_busy",
]);

function isInterrupted(error: unknown): boolean {
  return error instanceof FileTransferError && INTERRUPTIONS.has(error.code);
}

/** Progress and cancellation of one upload. */
interface UploadOptions {
  onProgress?: ((sent: number, total: number) => void) | undefined;
  signal?: AbortSignal | undefined;
}

/** The connection broke before the server answered an upload. */
function uploadBroken(): FileTransferError {
  return new FileTransferError(
    "The upload failed. Check your connection.",
    "network",
  );
}

/** PUT with XMLHttpRequest, which reports upload progress. */
function xhrUpload(
  url: string,
  body: Blob,
  options: UploadOptions,
): Promise<UploadAnswer> {
  const { signal, onProgress } = options;
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const onAbort = () => {
      xhr.abort();
    };
    const settle = () => {
      signal?.removeEventListener("abort", onAbort);
    };
    xhr.open("PUT", url);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (event) => {
      onProgress?.(event.loaded, event.total || body.size);
    };
    xhr.onload = () => {
      settle();
      resolve({ status: xhr.status, body: xhr.responseText });
    };
    xhr.onerror = () => {
      settle();
      reject(uploadBroken());
    };
    xhr.onabort = () => {
      settle();
      reject(
        signal
          ? abortError(signal)
          : new FileTransferError("Upload cancelled.", "cancelled"),
      );
    };
    signal?.addEventListener("abort", onAbort, { once: true });
    xhr.send(body);
  });
}

/**
 * Workspace file links, uploads and partial reads over HTTP.
 *
 * Links are signed URLs that `<img>`, `<video>`, native players and
 * downloaders use directly. Requests made in the same tick are batched into
 * one call per workspace, and links are cached until shortly before they
 * expire (cleared when server, organization or session change).
 */
class WorkspaceFiles {
  private readonly cache = new Map<string, WorkspaceFileLink>();
  private readonly queued = new Map<string, Pending[]>();
  private flushTimer: ReturnType<typeof setTimeout> | null = null;
  private generation = 0;
  private subscribed:
    | { client: ApiClient; unsubscribe: () => void }
    | undefined;

  constructor(
    private readonly api: () => ApiClient,
    private readonly fetchImpl: FetchLike | undefined,
  ) {}

  private reset(): void {
    this.generation += 1;
    this.cache.clear();
  }

  /** Follow the current REST client; a new client means a new context. */
  private subscribe(): void {
    const client = this.api();
    if (this.subscribed?.client === client) return;
    if (this.subscribed) {
      this.subscribed.unsubscribe();
      this.reset();
    }
    this.subscribed = {
      client,
      unsubscribe: client.onContextChange(() => {
        this.reset();
      }),
    };
  }

  private fetch(input: string, init: RequestInit): Promise<Response> {
    return (this.fetchImpl ?? fetch)(input, init);
  }

  /** Signed link and metadata for one workspace path (batched, cached). */
  link(
    workspaceId: string,
    path: string,
    signal?: AbortSignal,
  ): Promise<WorkspaceFileLink> {
    const cached = this.peekLink(workspaceId, path);
    if (cached) return Promise.resolve(cached);
    const promise = new Promise<WorkspaceFileLink>((resolve, reject) => {
      const list = this.queued.get(workspaceId) ?? [];
      list.push({ path, resolve, reject });
      this.queued.set(workspaceId, list);
      this.flushTimer ??= setTimeout(() => {
        this.flush();
      }, 0);
    });
    return withSignal(promise, signal);
  }

  /** The cached link, if still fresh (for synchronous rendering). */
  peekLink(workspaceId: string, path: string): WorkspaceFileLink | undefined {
    this.subscribe();
    const cached = this.cache.get(linkKey(workspaceId, path));
    return cached && isFresh(cached) ? cached : undefined;
  }

  /** Drop cached links after a file changed (one path or the workspace). */
  forget(workspaceId: string, path?: string): void {
    if (path !== undefined) {
      this.cache.delete(linkKey(workspaceId, path));
      return;
    }
    for (const cached of [...this.cache.keys()])
      if (cached.startsWith(`${workspaceId}\0`)) this.cache.delete(cached);
  }

  private flush(): void {
    this.flushTimer = null;
    const groups = [...this.queued.entries()];
    this.queued.clear();
    for (const [workspaceId, items] of groups) {
      const waiting = groupByPath(items);
      const paths = [...waiting.keys()];
      for (let start = 0; start < paths.length; start += LINK_BATCH_MAX) {
        const batch = paths
          .slice(start, start + LINK_BATCH_MAX)
          .map((path) => joinedRequest(path, waiting.get(path) ?? []));
        void this.request(workspaceId, batch);
      }
    }
  }

  private async request(workspaceId: string, batch: Pending[]): Promise<void> {
    const started = this.generation;
    try {
      const response = await this.api().post(
        "/workspaces/{workspace_id}/files/links/",
        {
          path: { workspace_id: workspaceId },
          body: { paths: batch.map((item) => item.path) },
        },
      );
      const byPath = new Map(
        response.files.map((entry) => [entry.path, entry]),
      );
      for (const item of batch) {
        const entry = byPath.get(item.path);
        if (!entry || entry.error) {
          item.reject(
            fileLinkError(nonEmpty(entry?.error) ?? "file_not_found"),
          );
          continue;
        }
        const link = workspaceFileLink(
          entry,
          response.expires_at,
          this.api().getContext().baseUrl,
        );
        if (started === this.generation)
          this.cache.set(linkKey(workspaceId, item.path), link);
        item.resolve(link);
      }
    } catch (error) {
      const failure = toError(error, "Could not reach the workspace.");
      for (const item of batch) item.reject(failure);
    }
  }

  /** Sign the upload of one file: the URL takes its bytes with a `PUT`. */
  private async signUpload(
    workspaceId: string,
    input: WorkspaceFileUploadInput,
    signal?: AbortSignal,
  ): Promise<string> {
    if (input.size > FILE_TRANSFER_MAX_BYTES)
      throw new FileTransferError(fileTransferLimitMessage(), "file_too_large");
    try {
      const response = await this.api().post(
        "/workspaces/{workspace_id}/files/uploads/",
        {
          path: { workspace_id: workspaceId },
          body: {
            directory: input.directory,
            filename: input.filename,
            size: input.size,
            conflict: input.conflict ?? "rename",
          },
          signal,
          repeat: true,
        },
      );
      return `${this.api().getContext().baseUrl}${response.upload_url}`;
    } catch (error) {
      throw toError(error, "The upload could not start.");
    }
  }

  /**
   * Upload one workspace file whose bytes `put` sends to the URL it gets; an
   * interrupted transfer starts again by itself. A `put` that rejects with
   * anything but a `FileTransferError` lost its connection.
   */
  async uploadWith(
    workspaceId: string,
    input: WorkspaceFileUploadInput,
    put: (uploadUrl: string) => Promise<UploadAnswer>,
    signal?: AbortSignal,
  ): Promise<WorkspaceFileUploadResult> {
    const url = await this.signUpload(workspaceId, input, signal);
    const result = await repeatRequest(
      async () => {
        if (signal?.aborted) throw abortError(signal);
        const answer = await put(url).catch((error: unknown) => {
          if (signal?.aborted) throw abortError(signal);
          throw error instanceof FileTransferError ? error : uploadBroken();
        });
        return uploadResult(answer);
      },
      REPEAT_UPLOAD,
      isInterrupted,
      signal,
    );
    this.forget(workspaceId, result.path);
    return result;
  }

  /**
   * Upload a Blob (browser `File`), with `XMLHttpRequest` where available for
   * progress; native apps send a file from disk with {@link uploadWith}.
   */
  upload(
    workspaceId: string,
    input: Omit<WorkspaceFileUploadInput, "size"> & {
      body: Blob;
    } & UploadOptions,
  ): Promise<WorkspaceFileUploadResult> {
    const { body, signal } = input;
    return this.uploadWith(
      workspaceId,
      { ...input, size: body.size },
      (url) => this.putBlob(url, body, input),
      signal,
    );
  }

  private async putBlob(
    url: string,
    body: Blob,
    options: UploadOptions,
  ): Promise<UploadAnswer> {
    if (typeof XMLHttpRequest !== "undefined")
      return xhrUpload(url, body, options);
    const { signal } = options;
    const response = await this.fetch(url, {
      method: "PUT",
      body,
      headers: { "Content-Type": "application/octet-stream" },
      ...(signal ? { signal } : {}),
    });
    return { status: response.status, body: await response.text() };
  }

  /** The first `maxBytes` of a file, for text previews. */
  async readBytes(
    workspaceId: string,
    path: string,
    options: { maxBytes: number; signal?: AbortSignal },
  ): Promise<WorkspaceFileBytes> {
    const fileLink = await this.link(workspaceId, path, options.signal);
    if (fileLink.type !== "file")
      throw new FileTransferError("The path is a directory.", "is_directory");
    const maxBytes = Math.max(1, Math.floor(options.maxBytes));
    if (fileLink.size === 0)
      return { link: fileLink, bytes: new Uint8Array(), truncated: false };
    const response = await this.fetchRange(
      fileLink.contentUrl,
      maxBytes,
      options.signal,
    );
    if (response.status !== 200 && response.status !== 206) {
      this.forget(workspaceId, path);
      throw responseError(response.status, await response.text());
    }
    const bytes = new Uint8Array(await response.arrayBuffer());
    return {
      link: fileLink,
      bytes: bytes.length > maxBytes ? bytes.slice(0, maxBytes) : bytes,
      truncated: fileLink.size > maxBytes,
    };
  }

  private async fetchRange(
    url: string,
    maxBytes: number,
    signal: AbortSignal | undefined,
  ): Promise<Response> {
    try {
      return await this.fetch(url, {
        headers: { Range: `bytes=0-${String(maxBytes - 1)}` },
        ...(signal ? { signal } : {}),
      });
    } catch (error) {
      throw toError(error, "Could not reach the workspace.");
    }
  }
}

function linkKey(workspaceId: string, path: string): string {
  return `${workspaceId}\0${path}`;
}

function isFresh(link: WorkspaceFileLink): boolean {
  return link.expiresAt - nowSeconds() > LINK_RENEW_MARGIN_SECONDS;
}

/** The workspace files API: plain functions, so callers may pass them around. */
export function createWorkspaceFilesApi(
  api: () => ApiClient,
  fetchImpl?: FetchLike,
) {
  const files = new WorkspaceFiles(api, fetchImpl);
  return {
    link: (workspaceId: string, path: string, signal?: AbortSignal) =>
      files.link(workspaceId, path, signal),
    peekLink: (workspaceId: string, path: string) =>
      files.peekLink(workspaceId, path),
    forget: (workspaceId: string, path?: string) => {
      files.forget(workspaceId, path);
    },
    uploadWith: (
      workspaceId: string,
      input: WorkspaceFileUploadInput,
      put: (uploadUrl: string) => Promise<UploadAnswer>,
      signal?: AbortSignal,
    ) => files.uploadWith(workspaceId, input, put, signal),
    upload: (
      workspaceId: string,
      input: Parameters<WorkspaceFiles["upload"]>[1],
    ) => files.upload(workspaceId, input),
    readBytes: (
      workspaceId: string,
      path: string,
      options: { maxBytes: number; signal?: AbortSignal },
    ) => files.readBytes(workspaceId, path, options),
  };
}

function responseError(status: number, body: string): FileTransferError {
  let detail = "";
  let code = `http_${String(status)}`;
  try {
    const payload: unknown = JSON.parse(body);
    if (isRecord(payload)) {
      if (typeof payload["detail"] === "string") detail = payload["detail"];
      if (typeof payload["code"] === "string") code = payload["code"];
    }
  } catch {
    // Not JSON: keep the status code.
  }
  return new FileTransferError(
    detail || `The server answered ${String(status)}.`,
    code,
    status,
  );
}

function uploadResult({
  status,
  body,
}: UploadAnswer): WorkspaceFileUploadResult {
  if (status !== 201) throw responseError(status, body);
  const payload: unknown = JSON.parse(body);
  if (
    !isRecord(payload) ||
    typeof payload["path"] !== "string" ||
    typeof payload["size"] !== "number"
  )
    throw new FileTransferError(
      "The server answered the upload without the file.",
      "invalid_response",
    );
  return { path: payload["path"], size: payload["size"] };
}

export type WorkspaceFilesApi = ReturnType<typeof createWorkspaceFilesApi>;

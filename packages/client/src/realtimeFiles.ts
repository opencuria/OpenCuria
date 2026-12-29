import { platformRandomUuid } from "@opencuria/chat-core/platformRandom";
import { isRecord } from "@opencuria/chat-core/records";
import { FileTransferError } from "./files";
import type { RealtimeRequestPort } from "./realtime";
import type {
  FileFindResult,
  FileFindResultEvent,
  FileListResult,
} from "./types/workspaces";

export interface RealtimeFileRequestOptions {
  /** List and find requests fail after this long without a reply. */
  timeoutMs?: number | undefined;
  createRequestId?: (() => string) | undefined;
}

const FILE_REQUEST_TIMEOUT_MS = 30_000;
/** Requests made while reconnecting wait this long (capped by the timeout). */
const CONNECT_WAIT_MS = 10_000;

type FileRequestKind = "list" | "find";

/** The reply payload of each request kind. */
interface FileResults {
  list: FileListResult;
  find: FileFindResultEvent;
}

const RESULT_EVENTS: Record<FileRequestKind, string> = {
  list: "files:list_result",
  find: "files:find_result",
};

/** What every pending request holds besides its kind and resolver. */
interface PendingRequest {
  requestId: string;
  workspaceId: string;
  path: string;
  reject: (error: Error) => void;
  timer?: ReturnType<typeof setTimeout>;
  /** Emits the request; again on the next connection when this one is lost. */
  send: () => void;
  /** Waits for a connection. */
  deferred: boolean;
  releaseRoom: () => void;
  removeAbortListener?: () => void;
}

type PendingFile = {
  [K in FileRequestKind]: PendingRequest & {
    kind: K;
    resolve: (data: FileResults[K]) => void;
  };
}[FileRequestKind];

/** One request before it is pending. */
interface FileRequest {
  workspaceId: string;
  path: string;
  emit: (requestId: string) => void;
  signal: AbortSignal | undefined;
}

function notConnected(): FileTransferError {
  return new FileTransferError("Socket is not connected", "disconnected");
}

function cancelled(): FileTransferError {
  return new FileTransferError("File read cancelled", "cancelled");
}

function timedOut(): FileTransferError {
  return new FileTransferError("File transfer timed out", "timeout");
}

function makeId(): string {
  return (
    platformRandomUuid() ??
    `file-${String(Date.now())}-${Math.random().toString(36).slice(2)}`
  );
}

/** A path of the workspace without `.`/`..` parts, backslashes or controls. */
function isSafeWorkspacePath(path: unknown): path is string {
  if (
    typeof path !== "string" ||
    !(path === "/workspace" || path.startsWith("/workspace/"))
  )
    return false;
  if (hasBackslashOrControl(path)) return false;
  return path.split("/").every((part) => part !== "." && part !== "..");
}

/** A backslash, a C0 control character or DEL. */
function hasBackslashOrControl(text: string): boolean {
  for (let index = 0; index < text.length; index++) {
    const code = text.charCodeAt(index);
    if (code === 0x5c || code <= 0x1f || code === 0x7f) return true;
  }
  return false;
}

function isListResult(
  data: Record<string, unknown>,
): data is Record<string, unknown> & FileListResult {
  return typeof data["path"] === "string" && Array.isArray(data["entries"]);
}

function isFindResult(
  data: Record<string, unknown>,
): data is Record<string, unknown> & FileFindResultEvent {
  return Array.isArray(data["paths"]);
}

/** The error a failed reply reports, or null for a successful one. */
function replyError(data: Record<string, unknown>): FileTransferError | null {
  const { error, code } = data;
  if (!error) return null;
  return new FileTransferError(
    typeof error === "string" ? error : JSON.stringify(error),
    typeof code === "string" && code ? code : "file_transfer_error",
  );
}

/**
 * Workspace directory listing and file search over Socket.IO: each request is
 * correlated with its reply by id, joins the workspace room while pending,
 * waits briefly for a reconnecting transport and goes out again on it.
 */
export class RealtimeFileRequests {
  private pending = new Map<string, PendingFile>();
  private readonly timeoutMs: number;

  constructor(
    private readonly port: RealtimeRequestPort,
    private readonly options: RealtimeFileRequestOptions = {},
  ) {
    this.timeoutMs = Math.max(1, options.timeoutMs ?? FILE_REQUEST_TIMEOUT_MS);
    for (const kind of ["list", "find"] as const)
      port.on(RESULT_EVENTS[kind], (data) => {
        this.onResult(kind, data);
      });
    port.onConnect(() => {
      this.sendDeferred();
    });
    port.onInterrupt((error) => {
      if (error.code === "disconnected" && port.available()) this.deferAll();
      else this.rejectAll(error);
    });
  }

  /** Search workspace-relative names. Wire `{path,name}` entries become full paths at the client boundary. */
  async findFiles(
    workspaceId: string,
    query: string,
    limit = 50,
    signal?: AbortSignal,
  ): Promise<FileFindResult> {
    const result = await this.request<FileFindResultEvent>(
      {
        workspaceId,
        path: query,
        signal,
        emit: (requestId) => {
          this.port.emit("frontend:files_find", {
            workspace_id: workspaceId,
            request_id: requestId,
            query,
            limit,
          });
        },
      },
      (base, resolve) => ({ ...base, kind: "find", resolve }),
    );
    return {
      ...result,
      paths: result.paths.flatMap((entry: unknown) => {
        const path = isRecord(entry) ? entry["path"] : undefined;
        // Require absolute paths in /workspace. Do not synthesize from a name;
        // this avoids turning malicious/out-of-root names into trusted targets.
        return isSafeWorkspacePath(path) ? [path] : [];
      }),
    };
  }

  listFiles(
    workspaceId: string,
    path: string,
    signal?: AbortSignal,
  ): Promise<FileListResult> {
    const wantedPath = path || "/workspace";
    return this.request<FileListResult>(
      {
        workspaceId,
        path: wantedPath,
        signal,
        emit: (requestId) => {
          this.port.emit("frontend:files_list", {
            workspace_id: workspaceId,
            request_id: requestId,
            path: wantedPath,
          });
        },
      },
      (base, resolve) => ({ ...base, kind: "list", resolve }),
    );
  }

  private request<T>(
    request: FileRequest,
    pendingOf: (
      base: PendingRequest,
      resolve: (data: T) => void,
    ) => PendingFile,
  ): Promise<T> {
    this.port.ensureContext();
    if (request.signal?.aborted) return Promise.reject(cancelled());
    if (!this.port.available()) return Promise.reject(notConnected());
    // A reconnecting transport gets a moment instead of failing the request
    // (often a user's retry) right away.
    this.port.revive();
    const requestId = this.options.createRequestId?.() ?? makeId();
    if (!requestId || this.pending.has(requestId)) {
      return Promise.reject(
        new FileTransferError(
          "Duplicate file request id",
          "duplicate_request_id",
        ),
      );
    }
    return new Promise<T>((resolve, reject) => {
      // Each request holds its own room reference until it settles; a context
      // change drops it without leaving the new context's rooms.
      const pending = pendingOf(
        {
          requestId,
          workspaceId: request.workspaceId,
          path: request.path,
          reject,
          send: () => {
            request.emit(requestId);
          },
          deferred: false,
          releaseRoom: this.port.holdWorkspace(request.workspaceId),
        },
        resolve,
      );
      this.pending.set(requestId, pending);
      this.watchAbort(pending, request.signal);
      if (this.port.connected()) this.send(pending);
      else this.defer(pending);
    });
  }

  private watchAbort(pending: PendingFile, signal: AbortSignal | undefined) {
    if (!signal) return;
    const abort = () => {
      this.fail(pending.requestId, cancelled());
    };
    signal.addEventListener("abort", abort, { once: true });
    pending.removeAbortListener = () => {
      signal.removeEventListener("abort", abort);
    };
  }

  private send(pending: PendingFile): void {
    pending.deferred = false;
    this.armTimer(pending, this.timeoutMs, timedOut());
    pending.send();
  }

  /**
   * Holding the room joined it before this request; while disconnected, the
   * connect handler joins and then sends.
   */
  private defer(pending: PendingFile): void {
    if (pending.deferred) return;
    pending.deferred = true;
    this.armTimer(
      pending,
      Math.min(CONNECT_WAIT_MS, this.timeoutMs),
      notConnected(),
    );
  }

  /** Nobody answers on a lost connection: ask again on the next one. */
  private deferAll(): void {
    for (const pending of this.pending.values()) this.defer(pending);
  }

  private armTimer(pending: PendingFile, delay: number, error: Error): void {
    clearTimeout(pending.timer);
    pending.timer = setTimeout(() => {
      this.fail(pending.requestId, error);
    }, delay);
  }

  /** Send requests held while disconnected; their reply deadline starts now. */
  private sendDeferred(): void {
    for (const pending of [...this.pending.values()])
      if (pending.deferred) this.send(pending);
  }

  private onResult(kind: FileRequestKind, data: unknown): void {
    if (!isRecord(data)) return;
    const requestId = data["request_id"];
    if (typeof requestId !== "string") return;
    const pending = this.pending.get(requestId);
    if (!pending) return;
    if (
      pending.workspaceId !== data["workspace_id"] ||
      (pending.kind !== "find" && pending.path !== data["path"])
    ) {
      this.fail(
        requestId,
        new FileTransferError(
          "File result context mismatch",
          "correlation_error",
        ),
      );
      return;
    }
    if (pending.kind !== kind) return;
    const error = replyError(data);
    if (error) this.fail(requestId, error);
    else this.resolve(pending, data);
  }

  private resolve(pending: PendingFile, data: Record<string, unknown>): void {
    if (pending.kind === "list" && isListResult(data)) pending.resolve(data);
    else if (pending.kind === "find" && isFindResult(data))
      pending.resolve(data);
    else {
      this.fail(
        pending.requestId,
        new FileTransferError("Malformed file result", "file_transfer_error"),
      );
      return;
    }
    this.clear(pending.requestId);
  }

  private clear(requestId: string): void {
    const pending = this.pending.get(requestId);
    if (!pending) return;
    clearTimeout(pending.timer);
    pending.removeAbortListener?.();
    pending.releaseRoom();
    this.pending.delete(requestId);
  }

  private fail(requestId: string, error: Error): void {
    const pending = this.pending.get(requestId);
    if (!pending) return;
    this.clear(requestId);
    pending.reject(error);
  }

  private rejectAll(error: Error): void {
    for (const requestId of [...this.pending.keys()])
      this.fail(requestId, error);
  }
}

import { FileTransferError } from "./files";
import type { RealtimeRequestPort } from "./realtime";
import type {
  FileFindResult,
  FileFindResultEvent,
  FileListResult,
} from "./types/workspaces";

export interface RealtimeFileRequestOptions {
  /** List and find requests fail after this long without a reply. */
  timeoutMs?: number;
  createRequestId?: () => string;
}

const FILE_REQUEST_TIMEOUT_MS = 30_000;
/** Requests made while reconnecting wait this long (capped by the timeout). */
const CONNECT_WAIT_MS = 10_000;

type FileRequestKind = "list" | "find";

const RESULT_EVENTS: Record<FileRequestKind, string> = {
  list: "files:list_result",
  find: "files:find_result",
};

interface PendingFile {
  requestId: string;
  workspaceId: string;
  path: string;
  kind: FileRequestKind;
  resolve: (data: any) => void;
  reject: (error: Error) => void;
  timer?: ReturnType<typeof setTimeout>;
  /** Emits the request once the transport connects; unset after sending. */
  send?: () => void;
  releaseRoom: () => void;
  removeAbortListener?: () => void;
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
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return `file-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function isSafeWorkspacePath(path: unknown): path is string {
  if (
    typeof path !== "string" ||
    !(path === "/workspace" || path.startsWith("/workspace/"))
  )
    return false;
  if (path.includes("\\") || /[\u0000-\u001f\u007f]/.test(path)) return false;
  return path.split("/").every((part) => part !== "." && part !== "..");
}

/**
 * Workspace directory listing and file search over Socket.IO: each request is
 * correlated with its reply by id, joins the workspace room while pending and
 * waits briefly for a reconnecting transport.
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
      port.on(RESULT_EVENTS[kind], (data) => this.onResult(kind, data));
    port.onConnect(() => this.sendDeferred());
    port.onInterrupt((error) => this.rejectAll(error));
  }

  /** Search workspace-relative names. Wire `{path,name}` entries become full paths at the client boundary. */
  async findFiles(
    workspaceId: string,
    query: string,
    limit = 50,
    signal?: AbortSignal,
  ): Promise<FileFindResult> {
    const result = await this.request<FileFindResultEvent>(
      "find",
      workspaceId,
      query,
      (requestId) => {
        this.port.emit("frontend:files_find", {
          workspace_id: workspaceId,
          request_id: requestId,
          query,
          limit,
        });
      },
      signal,
    );
    return {
      ...result,
      paths: result.paths.flatMap((entry) => {
        const path = entry?.path;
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
      "list",
      workspaceId,
      wantedPath,
      (requestId) => {
        this.port.emit("frontend:files_list", {
          workspace_id: workspaceId,
          request_id: requestId,
          path: wantedPath,
        });
      },
      signal,
    );
  }

  private request<T>(
    kind: FileRequestKind,
    workspaceId: string,
    path: string,
    emitRequest: (requestId: string) => void,
    signal?: AbortSignal,
  ): Promise<T> {
    this.port.ensureContext();
    if (signal?.aborted) return Promise.reject(cancelled());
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
      const pending: PendingFile = {
        requestId,
        workspaceId,
        path,
        kind,
        resolve,
        reject,
        releaseRoom: this.port.holdWorkspace(workspaceId),
      };
      this.pending.set(requestId, pending);
      this.armTimer(pending, this.timeoutMs, timedOut());
      if (signal) {
        const abort = () => this.fail(requestId, cancelled());
        signal.addEventListener("abort", abort, { once: true });
        pending.removeAbortListener = () =>
          signal.removeEventListener("abort", abort);
      }
      // Holding the room joined it before this request; while disconnected,
      // the connect handler joins and then sends.
      const send = () => {
        emitRequest(requestId);
      };
      if (this.port.connected()) {
        send();
      } else {
        pending.send = send;
        this.armTimer(
          pending,
          Math.min(CONNECT_WAIT_MS, this.timeoutMs),
          notConnected(),
        );
      }
    });
  }

  private armTimer(pending: PendingFile, delay: number, error: Error): void {
    clearTimeout(pending.timer);
    pending.timer = setTimeout(
      () => this.fail(pending.requestId, error),
      delay,
    );
  }

  /** Send requests held while disconnected; their reply deadline starts now. */
  private sendDeferred(): void {
    for (const pending of [...this.pending.values()]) {
      const send = pending.send;
      if (!send) continue;
      pending.send = undefined;
      this.armTimer(pending, this.timeoutMs, timedOut());
      send();
    }
  }

  private onResult(kind: FileRequestKind, data: any): void {
    if (!data || typeof data.request_id !== "string") return;
    const pending = this.pending.get(data.request_id);
    if (!pending) return;
    if (
      pending.workspaceId !== data.workspace_id ||
      (pending.kind !== "find" && pending.path !== data.path)
    ) {
      this.fail(
        data.request_id,
        new FileTransferError(
          "File result context mismatch",
          "correlation_error",
        ),
      );
      return;
    }
    if (pending.kind !== kind) return;
    if (data.error) {
      this.fail(
        data.request_id,
        new FileTransferError(data.error, data.code || "file_transfer_error"),
      );
      return;
    }
    pending.resolve(data);
    this.clear(data.request_id);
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

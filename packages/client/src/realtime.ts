import { io, type Socket } from "socket.io-client";
import { FileTransferError } from "./files";
import type {
  HarnessPartUpdatedEvent,
  HarnessPermissionRequiredEvent,
  HarnessPermissionResolvedEvent,
  HarnessQuestionRequiredEvent,
  HarnessQuestionResolvedEvent,
  HarnessScheduledMessagesEvent,
  HarnessSessionStatusEvent,
  HarnessSessionSummaryEvent,
  HarnessSteerQueueEvent,
  HarnessSubtaskFinishedEvent,
  HarnessSubtaskStartedEvent,
  HarnessTodoUpdatedEvent,
} from "@opencuria/chat-core/harness";
import type { FileFindResultEvent, FileListResult } from "./types/workspaces";

export interface RealtimeEventMap {
  "workspace:status_changed": {
    workspace_id: string;
    status: string;
    [key: string]: unknown;
  };
  "workspace:operation_changed": {
    workspace_id: string;
    active_operation: string | null;
    [key: string]: unknown;
  };
  "workspace:error": { workspace_id: string; task_id: string; error: string };
  "harness.part_updated": HarnessPartUpdatedEvent;
  "harness.permission_required": HarnessPermissionRequiredEvent;
  "harness.permission_resolved": HarnessPermissionResolvedEvent;
  "harness.question_required": HarnessQuestionRequiredEvent;
  "harness.question_resolved": HarnessQuestionResolvedEvent;
  "harness.session_status": HarnessSessionStatusEvent;
  "harness.session_summary": HarnessSessionSummaryEvent;
  "harness.conversations_changed": { workspace_id: string };
  "harness.steer_queue": HarnessSteerQueueEvent;
  "harness.scheduled_messages": HarnessScheduledMessagesEvent;
  "harness.todo_updated": HarnessTodoUpdatedEvent;
  "harness.subtask_started": HarnessSubtaskStartedEvent;
  "harness.subtask_finished": HarnessSubtaskFinishedEvent;
  "files:list_result": FileListResult;
  "files:find_result": FileFindResultEvent;
  "terminal:started": {
    workspace_id: string;
    terminal_id: string;
    task_id?: string;
  };
  /** `data` is base64 encoded PTY output. */
  "terminal:output": {
    workspace_id: string;
    terminal_id: string;
    data: string;
  };
  /** `reason` is `idle`, `evicted`, `detached`, `closed` or `exited`. */
  "terminal:closed": {
    workspace_id: string;
    terminal_id: string;
    reason?: string;
  };
  /** Desktop summaries never convey this client's own viewer lease. */
  "desktop:started": {
    workspace_id: string;
    task_id: string;
    proxy_url: string;
    computer_use_active?: boolean;
  };
  "desktop:stopped": { workspace_id: string; task_id: string };
  "desktop:viewer_released": {
    workspace_id: string;
    task_id: string;
    computer_use_active: boolean;
  };
}

export type SocketAuth = (
  callback: (data: Record<string, string>) => void,
) => void;

/** Small Socket.IO subset that also permits deterministic mock sockets in tests. */
export interface RealtimeSocket {
  connected: boolean;
  /** Server-assigned connection id while connected. */
  id?: string;
  active?: boolean;
  volatile?: { emit(event: string, ...args: any[]): RealtimeSocket };
  on(event: string, callback: (...args: any[]) => void): this;
  off(event: string, callback?: (...args: any[]) => void): this;
  emit(event: string, ...args: any[]): this;
  connect(): this;
  disconnect(): this;
}

export type SocketFactory = (
  uri: string,
  options: {
    path: string;
    transports: string[];
    reconnection: boolean;
    reconnectionDelay: number;
    reconnectionDelayMax: number;
    auth: SocketAuth;
  },
) => RealtimeSocket;

export interface RealtimeOptions {
  wsBaseUrl: string;
  getAccessToken: () => string | null;
  /** Context string changes when the API base URL, org, or auth generation changes. */
  getContextKey: () => string;
  onContextChange?: (callback: () => void) => () => void;
  refreshAccessToken: () => Promise<boolean>;
  socketFactory?: SocketFactory;
}

/** What request/response transports built on the realtime client use of it. */
export interface RealtimeRequestPort {
  /** Throws once disposed; applies a pending auth, organization or server change. */
  ensureContext(): void;
  /** A transport exists and is not suspended; it may still be reconnecting. */
  available(): boolean;
  connected(): boolean;
  /** Reconnect now if Socket.IO stopped retrying, as after a refused handshake. */
  revive(): void;
  emit(event: string, payload: unknown): void;
  /** Join a workspace room until released; a release after a context change is a no-op. */
  holdWorkspace(workspaceId: string): () => void;
  /** Server events of the current transport. */
  on(event: string, callback: (data: unknown) => void): () => void;
  /** After each connect, once workspace rooms are joined again. */
  onConnect(callback: () => void): () => void;
  /** In-flight requests can no longer be answered: disconnect, suspend, context change or dispose. */
  onInterrupt(callback: (error: Error) => void): () => void;
}

/** Reconnect backoff of Socket.IO; recovery from refused handshakes uses it too. */
const RECONNECT_DELAY_MS = 1_000;
const RECONNECT_DELAY_MAX_MS = 10_000;

type AnyCallback = (data: unknown) => void;

function reconnectDelay(attempt: number): number {
  return Math.min(RECONNECT_DELAY_MS * 2 ** attempt, RECONNECT_DELAY_MAX_MS);
}

/**
 * Framework-neutral Socket.IO event client. Logical event listeners and
 * workspace room ownership survive transport reconnects; request/response
 * transports (`realtimeFiles.ts`) build on its `requestPort()`.
 */
export class RealtimeClient {
  private socket: RealtimeSocket | null = null;
  private active = true;
  private disposed = false;
  private everConnected = false;
  private detachContextListener: (() => void) | undefined;
  private listeners = new Map<string, Set<AnyCallback>>();
  private listenerBindings = new WeakMap<
    RealtimeSocket,
    Map<string, Map<AnyCallback, AnyCallback>>
  >();
  private listenerSubscriptions = new Map<
    string,
    Map<AnyCallback, () => void>
  >();
  private workspaceOwners = new Map<string, number>();
  private workspaceEpoch = 0;
  private reconnectListeners = new Set<() => void>();
  private connectHooks = new Set<() => void>();
  private interruptHooks = new Set<(error: Error) => void>();
  /** Consecutive refused handshakes; drives the recovery backoff. */
  private authFailures = 0;
  private authRetryTimer: ReturnType<typeof setTimeout> | undefined;
  private contextKey: string;
  constructor(private readonly options: RealtimeOptions) {
    this.contextKey = options.getContextKey();
  }

  connect(): void {
    this.assertNotDisposed();
    if (!this.detachContextListener && this.options.onContextChange) {
      this.detachContextListener = this.options.onContextChange(() =>
        this.resetForContextChange(),
      );
    }
    this.resetForContextChange(false);
    if (!this.active) return;
    if (this.socket) {
      if (!this.socket.connected && !this.socket.active) this.socket.connect();
      return;
    }
    const factory =
      this.options.socketFactory ??
      ((uri, opts) => io(uri, opts as any) as unknown as Socket);
    const base = this.options.wsBaseUrl.replace(/\/+$/, "");
    const server = base ? new URL(base) : null;
    const prefix = server?.pathname.replace(/\/+$/, "") ?? "";
    const socket = factory(server ? `${server.origin}/frontend` : "/frontend", {
      path: `${prefix}/ws/runner`,
      transports: ["websocket", "polling"],
      reconnection: true,
      reconnectionDelay: RECONNECT_DELAY_MS,
      reconnectionDelayMax: RECONNECT_DELAY_MAX_MS,
      auth: (callback) => {
        const token = this.options.getAccessToken();
        callback(token ? { token } : {});
      },
    });
    this.socket = socket;
    this.bindSocket(socket);
  }

  disconnect(): void {
    if (this.disposed) return;
    this.clearAuthRetry();
    this.interrupt(
      new FileTransferError("Socket disconnected", "disconnected"),
    );
    this.socket?.disconnect();
  }

  /** Permanently release listeners, rooms, socket, and pending requests. */
  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.detachContextListener?.();
    this.detachContextListener = undefined;
    this.interrupt(
      new FileTransferError("Realtime client disposed", "disposed"),
    );
    this.detachSocket();
    this.listeners.clear();
    this.listenerSubscriptions.clear();
    this.workspaceOwners.clear();
    this.reconnectListeners.clear();
    this.connectHooks.clear();
    this.interruptHooks.clear();
  }

  /** Pause or resume native foreground transport without losing logical subscriptions. */
  setActive(active: boolean): void {
    this.assertNotDisposed();
    this.active = active;
    if (!active) {
      this.clearAuthRetry();
      this.interrupt(new FileTransferError("Socket suspended", "disconnected"));
      this.socket?.disconnect();
    } else {
      this.connect();
    }
  }

  on<E extends keyof RealtimeEventMap>(
    event: E,
    callback: (data: RealtimeEventMap[E]) => void,
  ): () => void;
  on<E extends string>(
    event: E,
    callback: (
      data: E extends keyof RealtimeEventMap ? RealtimeEventMap[E] : unknown,
    ) => void,
  ): () => void;
  on(event: string, callback: (data: unknown) => void): () => void {
    this.assertNotDisposed();
    const handlers = this.listeners.get(event) ?? new Set<AnyCallback>();
    const handler = callback as AnyCallback;
    handlers.add(handler);
    this.listeners.set(event, handlers);
    const unsubscribe = this.bindListener(this.socket, event, handler);
    const subscriptions =
      this.listenerSubscriptions.get(event) ??
      new Map<AnyCallback, () => void>();
    if (unsubscribe) subscriptions.set(handler, unsubscribe);
    this.listenerSubscriptions.set(event, subscriptions);
    return () => {
      const current = this.listeners.get(event);
      current?.delete(handler);
      this.listenerSubscriptions.get(event)?.get(handler)?.();
      this.listenerSubscriptions.get(event)?.delete(handler);
      if (current?.size === 0) this.listeners.delete(event);
      if (this.listenerSubscriptions.get(event)?.size === 0)
        this.listenerSubscriptions.delete(event);
    };
  }

  /** Releasing a context-changed subscription is intentionally a no-op. Obtain
   * fresh workspace handles after organization, auth, or API-base changes.
   */
  subscribeWorkspace(workspaceId: string): () => void {
    this.assertNotDisposed();
    this.resetForContextChange();
    const epoch = this.workspaceEpoch;
    const releaseOwner = this.addWorkspaceOwner(workspaceId);
    let released = false;
    return () => {
      if (released || this.disposed) return;
      released = true;
      if (epoch === this.workspaceEpoch) releaseOwner();
    };
  }

  onReconnect(callback: () => void): () => void {
    this.assertNotDisposed();
    this.reconnectListeners.add(callback);
    return () => this.reconnectListeners.delete(callback);
  }

  /** Send a frontend command through the current transport, if it exists. */
  emit(event: string, payload: unknown): boolean {
    this.assertNotDisposed();
    if (!this.socket) return false;
    this.socket.emit(event, payload);
    return true;
  }

  get isConnected(): boolean {
    return Boolean(this.socket?.connected);
  }

  /** Id of the live connection; the server binds per-client sessions to it. */
  get connectionId(): string | null {
    return this.socket?.connected ? (this.socket.id ?? null) : null;
  }

  get status(): "connected" | "connecting" | "disconnected" | "disposed" {
    if (this.disposed) return "disposed";
    if (this.socket?.connected) return "connected";
    if (this.active && this.socket) return "connecting";
    return "disconnected";
  }

  /** Port for request/response transports such as `RealtimeFileRequests`. */
  requestPort(): RealtimeRequestPort {
    const hook = <T>(hooks: Set<T>, callback: T) => {
      hooks.add(callback);
      return () => hooks.delete(callback);
    };
    return {
      ensureContext: () => {
        this.assertNotDisposed();
        this.resetForContextChange();
      },
      available: () => this.active && Boolean(this.socket),
      connected: () => this.isConnected,
      revive: () => this.revive(),
      emit: (event, payload) => {
        this.socket?.emit(event, payload);
      },
      holdWorkspace: (workspaceId) => this.subscribeWorkspace(workspaceId),
      on: (event, callback) => this.on(event, callback),
      onConnect: (callback) => hook(this.connectHooks, callback),
      onInterrupt: (callback) => hook(this.interruptHooks, callback),
    };
  }

  private bindSocket(socket: RealtimeSocket): void {
    socket.on("connect", () => {
      if (socket !== this.socket || this.disposed) return;
      const reconnect = this.everConnected;
      this.everConnected = true;
      this.authFailures = 0;
      this.clearAuthRetry();
      for (const workspaceId of this.workspaceOwners.keys())
        this.emitRoom("frontend:subscribe_workspace", workspaceId);
      for (const callback of [...this.connectHooks]) callback();
      if (reconnect)
        for (const callback of [...this.reconnectListeners]) callback();
    });
    socket.on("disconnect", () => {
      if (socket === this.socket)
        this.interrupt(
          new FileTransferError("Socket disconnected", "disconnected"),
        );
    });
    socket.on("connect_error", (error: Error) => {
      if (socket !== this.socket || !this.isAuthError(error?.message ?? ""))
        return;
      // Namespace authentication failures do not participate in Socket.IO's
      // automatic transport retry loop; explicitly reconnect after refresh.
      // Back off and retry while the refresh cannot get through (offline,
      // server restart) instead of staying down until the app is reopened.
      const attempt = this.authFailures++;
      void this.options
        .refreshAccessToken()
        .catch(() => false)
        .then((refreshed) =>
          this.retryHandshake(socket, refreshed ? 0 : reconnectDelay(attempt)),
        );
    });
    for (const [event, callbacks] of this.listeners) {
      const subscriptions =
        this.listenerSubscriptions.get(event) ??
        new Map<AnyCallback, () => void>();
      for (const callback of callbacks) {
        const unsubscribe = this.bindListener(socket, event, callback);
        if (unsubscribe) subscriptions.set(callback, unsubscribe);
      }
      this.listenerSubscriptions.set(event, subscriptions);
    }
  }

  private bindListener(
    socket: RealtimeSocket | null,
    event: string,
    callback: AnyCallback,
  ): (() => void) | undefined {
    if (!socket) return undefined;
    const prior = this.listenerBindings.get(socket)?.get(event)?.get(callback);
    if (prior) return () => socket.off(event, prior);
    const binding = (data: unknown): void => {
      if (socket === this.socket) callback(data);
    };
    const events =
      this.listenerBindings.get(socket) ??
      new Map<string, Map<AnyCallback, AnyCallback>>();
    const bindings = events.get(event) ?? new Map<AnyCallback, AnyCallback>();
    bindings.set(callback, binding);
    events.set(event, bindings);
    this.listenerBindings.set(socket, events);
    socket.on(event, binding);
    return () => {
      socket.off(event, binding);
      bindings.delete(callback);
    };
  }

  private retryHandshake(socket: RealtimeSocket, delay: number): void {
    this.clearAuthRetry();
    const retry = () => {
      this.authRetryTimer = undefined;
      if (socket !== this.socket || this.disposed || !this.active) return;
      if (socket.connected || socket.active) return;
      // Backing off without any token (signed out) has nothing to retry with.
      if (delay > 0 && !this.options.getAccessToken()) return;
      socket.connect();
    };
    if (delay <= 0) retry();
    else this.authRetryTimer = setTimeout(retry, delay);
  }

  private clearAuthRetry(): void {
    if (this.authRetryTimer === undefined) return;
    clearTimeout(this.authRetryTimer);
    this.authRetryTimer = undefined;
  }

  /** Reconnect now if Socket.IO stopped retrying, as after a refused handshake. */
  private revive(): void {
    const socket = this.socket;
    if (!socket || !this.active || socket.connected || socket.active) return;
    this.clearAuthRetry();
    socket.connect();
  }

  private detachSocket(): void {
    this.clearAuthRetry();
    this.authFailures = 0;
    if (!this.socket) return;
    this.socket.disconnect();
    this.socket = null;
    this.everConnected = false;
  }

  private resetForContextChange(reconnect = true): void {
    if (this.disposed) return;
    const next = this.options.getContextKey();
    if (next === this.contextKey) return;
    this.contextKey = next;
    this.interrupt(
      new FileTransferError(
        "Authentication or organization context changed",
        "context_changed",
      ),
    );
    for (const subscriptions of this.listenerSubscriptions.values()) {
      for (const unsubscribe of subscriptions.values()) unsubscribe();
    }
    this.listenerSubscriptions.clear();
    this.workspaceOwners.clear();
    this.workspaceEpoch += 1;
    this.detachSocket();
    if (reconnect && this.active) this.connect();
  }

  private addWorkspaceOwner(workspaceId: string): () => void {
    const count = this.workspaceOwners.get(workspaceId) ?? 0;
    this.workspaceOwners.set(workspaceId, count + 1);
    if (count === 0) this.emitRoom("frontend:subscribe_workspace", workspaceId);
    let released = false;
    return () => {
      if (released || this.disposed) return;
      released = true;
      const current = this.workspaceOwners.get(workspaceId) ?? 0;
      if (current <= 1) {
        this.workspaceOwners.delete(workspaceId);
        this.emitRoom("frontend:unsubscribe_workspace", workspaceId);
      } else {
        this.workspaceOwners.set(workspaceId, current - 1);
      }
    };
  }

  private emitRoom(event: string, workspaceId: string): void {
    if (this.socket?.connected)
      this.socket.emit(event, { workspace_id: workspaceId });
  }

  private interrupt(error: Error): void {
    for (const callback of [...this.interruptHooks]) callback(error);
  }

  private isAuthError(message: string): boolean {
    const value = message.toLowerCase();
    return ["auth", "401", "unauthorized", "forbidden", "expired token"].some(
      (part) => value.includes(part),
    );
  }

  private assertNotDisposed(): void {
    if (this.disposed)
      throw new FileTransferError("Realtime client disposed", "disposed");
  }
}

import { io } from "socket.io-client";
import { FileTransferError } from "./files";
import type {
  ClientEvents,
  ServerEvents,
} from "@opencuria/chat-core/generated/realtimeFrontend";

type SocketAuth = (callback: (data: Record<string, string>) => void) => void;

/** Small Socket.IO subset that also permits deterministic mock sockets in tests. */
export interface RealtimeSocket {
  connected: boolean;
  /** Server-assigned connection id while connected. */
  id?: string | undefined;
  active?: boolean | undefined;
  on(event: string, callback: (...args: unknown[]) => void): this;
  off(event: string, callback?: (...args: unknown[]) => void): this;
  emit(event: string, ...args: unknown[]): this;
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
  onContextChange?: ((callback: () => void) => () => void) | undefined;
  refreshAccessToken: () => Promise<boolean>;
  socketFactory?: SocketFactory | undefined;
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
  emit<E extends keyof ClientEvents>(event: E, payload: ClientEvents[E]): void;
  /** Join a workspace room until released; a release after a context change is a no-op. */
  holdWorkspace(workspaceId: string): () => void;
  /** Server events of the current transport. */
  on(event: string, callback: (data: unknown) => void): () => void;
  /** After each connect, once workspace rooms are joined again. */
  onConnect(callback: () => void): () => void;
  /** In-flight requests can no longer be answered: disconnect (`disconnected`), suspend, context change or dispose. */
  onInterrupt(callback: (error: FileTransferError) => void): () => void;
}

/** Reconnect backoff of Socket.IO; recovery from refused handshakes uses it too. */
const RECONNECT_DELAY_MS = 1_000;
const RECONNECT_DELAY_MAX_MS = 10_000;
/**
 * Clients of a server that restarts come back within this time, not all in the
 * same moment; the first pause lets the old connection close.
 */
const RESTART_PAUSE_MS = 200;
const RESTART_SPREAD_MS = 1_300;
/** How long the listeners of a reconnect wait for the workspace rooms at most. */
const ROOMS_PATIENCE_MS = 5_000;

type AnyCallback = (data: unknown) => void;

/** Socket.IO's own client. */
const ioSocketFactory: SocketFactory = (uri, options) => io(uri, options);

/** Connection URI and Engine.IO path of the `/frontend` namespace. */
function frontendEndpoint(wsBaseUrl: string): { uri: string; path: string } {
  const base = wsBaseUrl.replace(/\/+$/, "");
  const server = base ? new URL(base) : null;
  const prefix = server?.pathname.replace(/\/+$/, "") ?? "";
  return {
    uri: server ? `${server.origin}/frontend` : "/frontend",
    path: `${prefix}/ws/runner`,
  };
}

function reconnectDelay(attempt: number): number {
  return Math.min(RECONNECT_DELAY_MS * 2 ** attempt, RECONNECT_DELAY_MAX_MS);
}

/** When this client connects again after its server restarts. */
function restartDelay(): number {
  return RESTART_PAUSE_MS + Math.random() * RESTART_SPREAD_MS;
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
  /** Events may be missing at the next connect: there was one, or it failed. */
  private behind = false;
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
  private interruptHooks = new Set<(error: FileTransferError) => void>();
  /** The server announced that it closes this connection to restart. */
  private serverRestarting = false;
  /** Consecutive refused handshakes; drives the recovery backoff. */
  private refusals = 0;
  /** Whether the last refused handshake was followed by a new token. */
  private hasNewToken = false;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  /** Catches up without the workspace rooms when the server is slow to answer. */
  private roomsTimer: ReturnType<typeof setTimeout> | undefined;
  private contextKey: string;
  constructor(private readonly options: RealtimeOptions) {
    this.contextKey = options.getContextKey();
  }

  connect(): void {
    this.assertNotDisposed();
    this.watchContext();
    this.resetForContextChange(false);
    if (!this.active) return;
    if (this.socket) {
      if (!this.socket.connected && !this.socket.active) this.socket.connect();
      return;
    }
    const factory = this.options.socketFactory ?? ioSocketFactory;
    const { uri, path } = frontendEndpoint(this.options.wsBaseUrl);
    const socket = factory(uri, {
      path,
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

  private watchContext(): void {
    if (this.detachContextListener || !this.options.onContextChange) return;
    this.detachContextListener = this.options.onContextChange(() => {
      this.resetForContextChange();
    });
  }

  disconnect(): void {
    if (this.disposed) return;
    this.clearRetry();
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
      this.clearRetry();
      this.interrupt(new FileTransferError("Socket suspended", "disconnected"));
      this.socket?.disconnect();
    } else {
      this.connect();
    }
  }

  /** Server events of the realtime contract, plus Socket.IO's own events. */
  on<E extends keyof ServerEvents>(
    event: E,
    callback: (data: ServerEvents[E]) => void,
  ): () => void;
  on<E extends string>(
    event: E,
    callback: (
      data: E extends keyof ServerEvents ? ServerEvents[E] : unknown,
    ) => void,
  ): () => void;
  on(event: string, callback: (data: unknown) => void): () => void {
    this.assertNotDisposed();
    const handlers = this.listeners.get(event) ?? new Set<AnyCallback>();
    const handler = callback;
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

  /**
   * Connected after a time without: whatever is shown may be out of date. The
   * workspace rooms are joined by then, so what happens after a load is an event.
   */
  onReconnect(callback: () => void): () => void {
    this.assertNotDisposed();
    this.reconnectListeners.add(callback);
    return () => this.reconnectListeners.delete(callback);
  }

  /** Send a frontend command through the current transport, if it exists. */
  emit<E extends keyof ClientEvents>(
    event: E,
    payload: ClientEvents[E],
  ): boolean {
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
      revive: () => {
        this.revive();
      },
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
      const reconnect = this.behind;
      this.behind = true;
      this.serverRestarting = false;
      this.refusals = 0;
      this.hasNewToken = false;
      this.clearRetry();
      const rooms = this.joinRooms();
      for (const callback of [...this.connectHooks]) callback();
      if (reconnect) this.catchUpAfter(rooms);
    });
    // A changed share may grant a held workspace's events: ask again (the
    // server checks the access; members who lost it were already removed).
    socket.on("workspace:sharing_changed", (data: unknown) => {
      if (socket !== this.socket || this.disposed) return;
      const workspaceId = (data as { workspace_id?: unknown } | null)
        ?.workspace_id;
      if (
        typeof workspaceId === "string" &&
        this.workspaceOwners.has(workspaceId)
      )
        this.emitRoom("frontend:subscribe_workspace", workspaceId);
    });
    socket.on("server:restarting", () => {
      if (socket === this.socket) this.serverRestarting = true;
    });
    socket.on("disconnect", (reason: unknown) => {
      if (socket !== this.socket) return;
      this.interrupt(
        new FileTransferError("Socket disconnected", "disconnected"),
      );
      // Socket.IO never reconnects after the server closed the connection,
      // as it does when it restarts or the login session ends (e.g. a password
      // change). Reconnect with the current token: a renewed session gets
      // through, an ended one is refused and its refresh signs the client out.
      if (reason === "io server disconnect")
        this.retryHandshake(socket, this.serverRestarting ? restartDelay() : 0);
    });
    socket.on("connect_error", () => {
      if (socket !== this.socket) return;
      this.behind = true;
      // Socket.IO tries a lost transport again, a refused handshake never. Back
      // off and try again for as long as the server refuses, whatever for,
      // instead of staying down until the app is reopened.
      if (socket.active) return;
      const attempt = this.refusals++;
      void this.options
        .refreshAccessToken()
        .catch(() => false)
        .then((renewed) => {
          // An expired token is the usual reason. If the server refuses the new
          // one, too, the reason is its own.
          const soon = renewed && !this.hasNewToken;
          this.hasNewToken = renewed;
          this.retryHandshake(socket, soon ? 0 : reconnectDelay(attempt));
        });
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
    if (prior)
      return () => {
        socket.off(event, prior);
      };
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
    this.clearRetry();
    const retry = () => {
      this.retryTimer = undefined;
      if (socket !== this.socket || this.disposed || !this.active) return;
      if (socket.connected || socket.active) return;
      // Backing off without any token (signed out) has nothing to retry with.
      if (delay > 0 && !this.options.getAccessToken()) return;
      socket.connect();
    };
    if (delay <= 0) retry();
    else this.retryTimer = setTimeout(retry, delay);
  }

  private clearRetry(): void {
    if (this.retryTimer === undefined) return;
    clearTimeout(this.retryTimer);
    this.retryTimer = undefined;
  }

  /** Reconnect now if Socket.IO stopped retrying, as after a refused handshake. */
  private revive(): void {
    const socket = this.socket;
    if (!socket || !this.active || socket.connected || socket.active) return;
    this.clearRetry();
    socket.connect();
  }

  private detachSocket(): void {
    this.clearRetry();
    this.refusals = 0;
    this.hasNewToken = false;
    this.serverRestarting = false;
    if (!this.socket) return;
    this.socket.disconnect();
    this.socket = null;
    this.behind = false;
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

  /** Join the rooms of the held workspaces; ends once the server did it. */
  private joinRooms(): Promise<unknown> {
    const joining = [...this.workspaceOwners.keys()].map(
      (workspaceId) =>
        new Promise<void>((joined) => {
          this.emitRoom("frontend:subscribe_workspace", workspaceId, joined);
        }),
    );
    return Promise.all(joining);
  }

  /** Tell the listeners of a reconnect once its `rooms` are joined. */
  private catchUpAfter(rooms: Promise<unknown>): void {
    const socket = this.socket;
    const catchUp = () => {
      clearTimeout(this.roomsTimer);
      if (socket !== this.socket || !this.isConnected) return;
      for (const callback of [...this.reconnectListeners]) callback();
    };
    // A server that is slow, as while its database is away, does not hold them up.
    // They hear of its rooms all the same: until then events were missing.
    clearTimeout(this.roomsTimer);
    this.roomsTimer = setTimeout(catchUp, ROOMS_PATIENCE_MS);
    void rooms.then(catchUp);
  }

  private emitRoom(
    event: "frontend:subscribe_workspace" | "frontend:unsubscribe_workspace",
    workspaceId: string,
    answered?: () => void,
  ): void {
    const payload = { workspace_id: workspaceId };
    if (!this.socket?.connected) return;
    if (answered) this.socket.emit(event, payload, answered);
    else this.socket.emit(event, payload);
  }

  private interrupt(error: FileTransferError): void {
    clearTimeout(this.roomsTimer);
    for (const callback of [...this.interruptHooks]) callback(error);
  }

  private assertNotDisposed(): void {
    if (this.disposed)
      throw new FileTransferError("Realtime client disposed", "disposed");
  }
}

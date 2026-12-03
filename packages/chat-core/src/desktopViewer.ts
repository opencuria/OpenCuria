/**
 * Desktop viewer lease coordination shared by the webapp and the native app.
 *
 * A client that shows a workspace desktop holds a viewer *intent*: its
 * `viewer_client_id` plus a monotonically increasing `intent_revision`. The
 * coordinator starts, observes, renews and releases that intent through a
 * transport port and never infers ownership from global desktop events.
 *
 * Sessions are plain records. Adapters observe them either by wrapping each
 * record (`track`, e.g. Vue's `reactive`) or through `subscribe`/`snapshot`
 * (immutable snapshots for React's `useSyncExternalStore`).
 */

import type { components } from "./generated/openapi";
import { nonEmpty } from "./text";

export type DesktopViewerIntent =
  components["schemas"]["DesktopViewerIntentIn"];

export type DesktopStatus = components["schemas"]["DesktopStatusOut"];

/** REST port of the coordinator; `@opencuria/client/desktop` implements it. */
export interface DesktopViewerTransport {
  start(
    workspaceId: string,
    intent: DesktopViewerIntent,
    signal: AbortSignal,
  ): Promise<unknown>;
  stop(workspaceId: string, intent: DesktopViewerIntent): Promise<unknown>;
  renew(
    workspaceId: string,
    intent: DesktopViewerIntent,
    signal: AbortSignal,
  ): Promise<unknown>;
  status(
    workspaceId: string,
    viewerClientId: string,
    signal: AbortSignal,
  ): Promise<DesktopStatus>;
}

const UUID_RE = /^[\da-f]{8}(-[\da-f]{4}){3}-[\da-f]{12}$/;

function uuidFromHex(hex: string): string {
  return [
    hex.slice(0, 8),
    hex.slice(8, 12),
    hex.slice(12, 16),
    hex.slice(16, 20),
    hex.slice(20),
  ].join("-");
}

/** The parts of Web Crypto the id needs; either may be missing. */
interface ViewerCrypto {
  randomUUID?: () => string;
  getRandomValues?: (array: Uint8Array) => Uint8Array;
}

/** RFC 4122 UUID. Safari and non-secure pages omit crypto.randomUUID. */
export function createViewerClientId(): string {
  const cryptoApi = (globalThis as { crypto?: ViewerCrypto }).crypto;
  return (
    randomUuid(cryptoApi) ??
    uuidFromRandomBytes(cryptoApi) ??
    uuidFromMathRandom()
  );
}

function randomUuid(cryptoApi: ViewerCrypto | undefined): string | undefined {
  try {
    const uuid = cryptoApi?.randomUUID?.();
    return typeof uuid === "string" && UUID_RE.test(uuid) ? uuid : undefined;
  } catch {
    // randomUUID throws in some non-secure contexts; use getRandomValues.
    return undefined;
  }
}

function uuidFromRandomBytes(
  cryptoApi: ViewerCrypto | undefined,
): string | undefined {
  try {
    const bytes = cryptoApi?.getRandomValues?.(new Uint8Array(16));
    if (bytes?.length !== 16) return undefined;
    const hex = Array.from(bytes, (byte, index) =>
      versionedByte(byte, index).toString(16).padStart(2, "0"),
    ).join("");
    return uuidFromHex(hex);
  } catch {
    // Fall through so module init never throws.
    return undefined;
  }
}

/** A random byte with the RFC 4122 version 4 and variant bits set. */
function versionedByte(byte: number, index: number): number {
  if (index === 6) return (byte & 0x0f) | 0x40;
  if (index === 8) return (byte & 0x3f) | 0x80;
  return byte;
}

function uuidFromMathRandom(): string {
  const nibbles = Array.from({ length: 32 }, () =>
    Math.floor(Math.random() * 16),
  );
  nibbles[12] = 4;
  nibbles[16] = ((nibbles[16] ?? 0) & 0x3) | 0x8;
  return uuidFromHex(nibbles.map((nibble) => nibble.toString(16)).join(""));
}

const DESKTOP_RENEW_MS = 45_000;
const POLL_MS = 1_000;
const STARTUP_OBSERVE_MS = 1_000;
/** @internal Exported for its tests. */
export const DESKTOP_STARTUP_MS = 30_000;
const DESKTOP_REQUEST_TIMEOUT_MS = 10_000;
const MAX_START_ATTEMPTS = 3;
/**
 * Navigation unmounts a surface before its replacement retains the intent.
 * @internal Exported for its tests.
 */
export const RELEASE_GRACE_MS = 1_500;

interface DeferredRelease {
  timer: ReturnType<typeof setTimeout>;
  resolve: (released: boolean) => void;
}

export interface ViewerSession {
  revision: number;
  epoch: string | null;
  leaseState: string;
  wanted: boolean;
  connecting: boolean;
  error: string | null;
  status: DesktopStatus | null;
  owners: Set<object>;
  pending: Promise<void> | null;
  observation: number;
  startupDeadline: number;
  startAttempts: number;
  timer: ReturnType<typeof setTimeout> | null;
  startupTimer: ReturnType<typeof setTimeout> | null;
  release: DeferredRelease | null;
}

/** The observable part of a session, immutable for React snapshots. */
export interface DesktopViewerSnapshot {
  readonly revision: number;
  readonly epoch: string | null;
  readonly leaseState: string;
  readonly wanted: boolean;
  readonly connecting: boolean;
  readonly error: string | null;
  readonly status: DesktopStatus | null;
  /** Lease held and the desktop route ready: mount the viewer. */
  readonly ready: boolean;
  /** Startup could not be confirmed within its deadline. */
  readonly startupFailed: boolean;
  /**
   * Proxy route of this client's desktop while one is reported, also during
   * transient outages. A mounted viewer stays on it; a new one waits for `ready`.
   */
  readonly route: string | null;
}

export interface DesktopViewerCoordinatorOptions {
  transport: DesktopViewerTransport;
  /** Defaults to a new random id; never share it between browser tabs. */
  viewerClientId?: string;
  /** Wraps each new session record before use, e.g. Vue's `reactive`. */
  track?: (session: ViewerSession) => ViewerSession;
}

export interface DesktopViewerCoordinator {
  readonly viewerClientId: string;
  /** The live, mutable session record (created on first access). */
  session(workspaceId: string): ViewerSession;
  /** Cached immutable view of the session; replaced on every change. */
  snapshot(workspaceId: string): DesktopViewerSnapshot;
  /** Notified (coalesced per microtask) whenever the session changes. */
  subscribe(workspaceId: string, listener: () => void): () => void;
  /** The intent the viewer URL must carry, or null while none is wanted. */
  intent(workspaceId: string): DesktopViewerIntent | null;
  /** Query own lease, never infer ownership from global desktop events. */
  refresh(workspaceId: string, renew?: boolean): Promise<DesktopStatus | null>;
  /** Count a surface as owner; cancels a pending deferred release. */
  retain(workspaceId: string, owner: object): void;
  /** Start (or recover) this client's viewer intent. */
  acquire(workspaceId: string, recovery?: boolean): Promise<void>;
  /** Final release: immediately sends a tombstone, even while starting. */
  close(workspaceId: string): Promise<boolean>;
  /** Last surface gone: release after a grace period unless re-retained. */
  release(workspaceId: string, owner: object): Promise<boolean>;
  /**
   * The viewer lost its connection. Without a mounted viewer a still-wanted
   * intent is restored via `start`; otherwise the lease is renewed and
   * confirmed. Resolves true when a mounted viewer should remount.
   */
  reconnect(
    workspaceId: string,
    viewerMounted: boolean,
    start?: () => Promise<void>,
  ): Promise<boolean>;
}

function isReady(session: ViewerSession): boolean {
  return (
    session.leaseState === "held" &&
    Boolean(session.status?.active) &&
    Boolean(session.status?.proxy_url)
  );
}

function withDesktopRequest<T>(
  request: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  const controller = new AbortController();
  let timeout: ReturnType<typeof setTimeout> | undefined;
  const requestPromise = Promise.resolve().then(() =>
    request(controller.signal),
  );
  const deadline = new Promise<never>((_, reject) => {
    timeout = setTimeout(() => {
      controller.abort();
      reject(new Error("Desktop request timed out"));
    }, DESKTOP_REQUEST_TIMEOUT_MS);
  });
  return Promise.race([requestPromise, deadline]).finally(() => {
    if (timeout !== undefined) clearTimeout(timeout);
  });
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function newSession(): ViewerSession {
  return {
    revision: 0,
    epoch: null,
    leaseState: "unknown",
    wanted: false,
    connecting: false,
    error: null,
    status: null,
    owners: new Set(),
    pending: null,
    timer: null,
    startupTimer: null,
    observation: 0,
    startupDeadline: 0,
    startAttempts: 0,
    release: null,
  };
}

/** A failed startup with no request left that could confirm it. */
function hasStartupFailed(current: ViewerSession): boolean {
  return Boolean(
    current.startupDeadline && !current.connecting && current.error,
  );
}

/**
 * The proxy route of this client's wanted desktop while one is reported for
 * its revision (or for no revision).
 */
function routeOf(current: ViewerSession): string | null {
  const { status } = current;
  if (!current.wanted || hasStartupFailed(current) || !status?.active)
    return null;
  const revision = status.revision ?? null;
  return revision === null || revision === current.revision
    ? (nonEmpty(status.proxy_url) ?? null)
    : null;
}

function cancelTimer(current: ViewerSession): void {
  if (current.timer !== null) clearTimeout(current.timer);
  current.timer = null;
}

function cancelStartupTimer(current: ViewerSession): void {
  if (current.startupTimer !== null) clearTimeout(current.startupTimer);
  current.startupTimer = null;
}

function isCurrent(current: ViewerSession, revision: number): boolean {
  return (
    current.wanted && current.owners.size > 0 && current.revision === revision
  );
}

/** The intent of `revision` was given up and nothing newer is wanted. */
function stillReleased(current: ViewerSession, revision: number): boolean {
  return current.revision === revision && !current.wanted;
}

function startupExpired(current: ViewerSession): boolean {
  return (
    Boolean(current.startupDeadline) && Date.now() >= current.startupDeadline
  );
}

function failStartup(current: ViewerSession): void {
  cancelTimer(current);
  cancelStartupTimer(current);
  current.pending = null;
  current.observation += 1;
  current.connecting = false;
  current.error =
    "Desktop startup could not be confirmed. Close and try again.";
}

function scheduleStartupDeadline(
  current: ViewerSession,
  revision: number,
): void {
  cancelStartupTimer(current);
  const delay = Math.max(0, current.startupDeadline - Date.now());
  current.startupTimer = setTimeout(() => {
    current.startupTimer = null;
    if (!isCurrent(current, revision) || !current.startupDeadline) return;
    failStartup(current);
  }, delay);
}

/** Bound the readiness poll of a held intent by a fresh startup deadline. */
function startReadinessDeadline(
  current: ViewerSession,
  revision: number,
): void {
  current.startupDeadline = Date.now() + DESKTOP_STARTUP_MS;
  scheduleStartupDeadline(current, revision);
}

/** A status showed the intent ended or was replaced: start it again. */
const RECOVER = Symbol("recover");

/** One status observation of a session and the request it belongs to. */
interface Observation {
  workspaceId: string;
  current: ViewerSession;
  revision: number;
  wanted: boolean;
  id: number;
}

/** What a status report changed in the session. */
interface StatusChange {
  wasReady: boolean;
  epochChanged: boolean;
  state: DesktopStatus["viewer_lease_state"];
  remoteRevision: number | null;
}

/** The per-client registry of desktop viewer sessions. */
class DesktopViewerRegistry {
  readonly viewerClientId: string;
  private readonly transport: DesktopViewerTransport;
  private readonly track: (session: ViewerSession) => ViewerSession;
  private readonly sessions = new Map<string, ViewerSession>();
  private readonly snapshots = new Map<string, DesktopViewerSnapshot>();
  private readonly listeners = new Map<string, Set<() => void>>();
  private readonly pendingNotifications = new Set<string>();

  constructor(options: DesktopViewerCoordinatorOptions) {
    this.transport = options.transport;
    this.viewerClientId = options.viewerClientId ?? createViewerClientId();
    this.track = options.track ?? ((session: ViewerSession) => session);
  }

  private notify(workspaceId: string): void {
    this.snapshots.delete(workspaceId);
    if (this.pendingNotifications.has(workspaceId)) return;
    this.pendingNotifications.add(workspaceId);
    queueMicrotask(() => {
      this.pendingNotifications.delete(workspaceId);
      for (const listener of [...(this.listeners.get(workspaceId) ?? [])])
        listener();
    });
  }

  session(workspaceId: string): ViewerSession {
    const existing = this.sessions.get(workspaceId);
    if (existing) return existing;
    const observed = new Proxy(newSession(), {
      set: (target, key, value) => {
        const changed = !Object.is(Reflect.get(target, key), value);
        Reflect.set(target, key, value);
        if (changed) this.notify(workspaceId);
        return true;
      },
    });
    const tracked = this.track(observed);
    this.sessions.set(workspaceId, tracked);
    return tracked;
  }

  snapshot(workspaceId: string): DesktopViewerSnapshot {
    const cached = this.snapshots.get(workspaceId);
    if (cached) return cached;
    const current = this.session(workspaceId);
    const next: DesktopViewerSnapshot = Object.freeze({
      revision: current.revision,
      epoch: current.epoch,
      leaseState: current.leaseState,
      wanted: current.wanted,
      connecting: current.connecting,
      error: current.error,
      status: current.status ? Object.freeze({ ...current.status }) : null,
      ready: current.wanted && isReady(current),
      startupFailed: hasStartupFailed(current),
      route: routeOf(current),
    });
    this.snapshots.set(workspaceId, next);
    return next;
  }

  subscribe(workspaceId: string, listener: () => void): () => void {
    const set = this.listeners.get(workspaceId) ?? new Set();
    this.listeners.set(workspaceId, set);
    set.add(listener);
    return () => {
      set.delete(listener);
      if (set.size === 0) this.listeners.delete(workspaceId);
    };
  }

  private intentOf(current: ViewerSession): DesktopViewerIntent {
    return {
      viewer_client_id: this.viewerClientId,
      intent_revision: current.revision,
    };
  }

  intent(workspaceId: string): DesktopViewerIntent | null {
    const current = this.session(workspaceId);
    return current.wanted && current.revision > 0
      ? this.intentOf(current)
      : null;
  }

  private schedule(
    workspaceId: string,
    current: ViewerSession,
    delay: number,
    renew = false,
  ): void {
    cancelTimer(current);
    if (!isCurrent(current, current.revision)) return;
    current.timer = setTimeout(() => {
      current.timer = null;
      void this.refresh(workspaceId, renew);
    }, delay);
  }

  refresh(workspaceId: string, renew = false): Promise<DesktopStatus | null> {
    const current = this.session(workspaceId);
    return this.observe(
      {
        workspaceId,
        current,
        revision: current.revision,
        wanted: current.wanted,
        id: ++current.observation,
      },
      renew,
    );
  }

  private isLatest(observation: Observation): boolean {
    const { current } = observation;
    return (
      current.observation === observation.id &&
      current.revision === observation.revision &&
      current.wanted === observation.wanted
    );
  }

  private async observe(
    observation: Observation,
    renew: boolean,
  ): Promise<DesktopStatus | null> {
    const { workspaceId, current, revision } = observation;
    try {
      if (
        renew &&
        isCurrent(current, revision) &&
        current.leaseState === "held"
      ) {
        // Renew is only allowed for a confirmed existing intent. Failed renewal
        // is followed by status, not by an implicit start.
        await withDesktopRequest((signal) =>
          this.transport.renew(workspaceId, this.intentOf(current), signal),
        ).catch(() => undefined);
        if (!this.isLatest(observation)) return null;
      }
      const status = await withDesktopRequest((signal) =>
        this.transport.status(workspaceId, this.viewerClientId, signal),
      );
      if (!this.isLatest(observation)) return null;
      const outcome = this.applyStatus(observation, status);
      if (outcome !== RECOVER) return outcome;
      current.pending = null;
      current.leaseState = "unknown";
      await this.acquire(workspaceId, true);
      // Recovery can replace an expired response with a fresh status snapshot.
      return current.status;
    } catch (error) {
      this.observationFailed(observation, error);
      return null;
    }
  }

  /** Take a reported status and poll on; RECOVER asks to start again. */
  private applyStatus(
    observation: Observation,
    status: DesktopStatus,
  ): DesktopStatus | null | typeof RECOVER {
    const { workspaceId, current, revision } = observation;
    if (startupExpired(current)) {
      failStartup(current);
      return null;
    }
    const change = recordStatus(current, status, revision);
    if (!isCurrent(current, current.revision)) {
      if (stillReleased(current, revision)) {
        current.status = null;
        current.leaseState = "released";
      }
      return status;
    }
    if (needsRecovery(current, change, revision)) return RECOVER;
    watchReadiness(current, change, revision);
    this.settle(workspaceId, current);
    return status;
  }

  /** Connecting polls status until the route is ready; held renews later. */
  private settle(workspaceId: string, current: ViewerSession): void {
    current.connecting = current.startupDeadline
      ? !isReady(current)
      : current.leaseState !== "held";
    if (isReady(current)) {
      current.startupDeadline = 0;
      current.startAttempts = 0;
      cancelStartupTimer(current);
      current.error = null;
    }
    if (current.connecting) {
      // Routing can lag durable lease ownership. Poll status only until both
      // are ready; do not renew the lease on each readiness observation.
      this.schedule(workspaceId, current, POLL_MS);
    } else {
      current.error = null;
      this.schedule(workspaceId, current, DESKTOP_RENEW_MS, true);
    }
  }

  private observationFailed(observation: Observation, error: unknown): void {
    const { workspaceId, current, revision } = observation;
    if (!this.isLatest(observation) || !isCurrent(current, revision)) return;
    if (startupExpired(current)) {
      failStartup(current);
      return;
    }
    current.error = messageOf(error);
    // An outage is not confirmation of this client's lease. Observe promptly while starting.
    current.leaseState = "unknown";
    const starting = Boolean(current.startupDeadline);
    this.schedule(
      workspaceId,
      current,
      starting ? STARTUP_OBSERVE_MS : DESKTOP_RENEW_MS,
      !starting,
    );
  }

  retain(workspaceId: string, owner: object): void {
    const current = this.session(workspaceId);
    cancelDeferredRelease(current);
    current.owners.add(owner);
  }

  acquire(workspaceId: string, recovery = false): Promise<void> {
    const current = this.session(workspaceId);
    if (current.owners.size === 0) return Promise.resolve();
    if (current.pending) return current.pending;
    if (current.wanted && isReady(current)) return Promise.resolve();
    cancelTimer(current);
    if (!recovery || !current.startupDeadline) {
      current.startupDeadline = Date.now() + DESKTOP_STARTUP_MS;
      current.startAttempts = 0;
    }
    if (
      current.startAttempts >= MAX_START_ATTEMPTS ||
      startupExpired(current)
    ) {
      failStartup(current);
      return Promise.resolve();
    }
    const revision = beginIntent(current);
    const request = this.start(workspaceId, current, revision);
    current.pending = request;
    return request;
  }

  /** Send the start of `revision` and observe it. */
  private async start(
    workspaceId: string,
    current: ViewerSession,
    revision: number,
  ): Promise<void> {
    const payload = this.intentOf(current);
    try {
      await withDesktopRequest((signal) =>
        this.transport.start(workspaceId, payload, signal),
      );
      if (!isCurrent(current, revision)) return;
      await this.refresh(workspaceId);
    } catch (error) {
      if (!isCurrent(current, revision)) return;
      if (startupExpired(current)) {
        failStartup(current);
      } else {
        current.error = messageOf(error);
        // The POST may have reached the runner. Preserve intent and observe only.
        this.schedule(workspaceId, current, STARTUP_OBSERVE_MS);
      }
    } finally {
      if (current.revision === revision) current.pending = null;
    }
  }

  async close(workspaceId: string): Promise<boolean> {
    const current = this.session(workspaceId);
    cancelDeferredRelease(current);
    if (!current.wanted) return true;
    const payload = this.intentOf(current);
    endIntent(current);
    try {
      await this.transport.stop(workspaceId, payload);
      if (stillReleased(current, payload.intent_revision)) {
        await this.refresh(workspaceId);
      }
      return true;
    } catch (error) {
      if (!stillReleased(current, payload.intent_revision)) return false;
      current.error = messageOf(error);
      // Retry the same tombstone during outages, never a newer intent.
      current.timer = setTimeout(() => {
        current.timer = null;
        if (!stillReleased(current, payload.intent_revision)) return;
        current.wanted = true;
        void this.close(workspaceId);
      }, DESKTOP_RENEW_MS);
      return false;
    }
  }

  release(workspaceId: string, owner: object): Promise<boolean> {
    const current = this.session(workspaceId);
    current.owners.delete(owner);
    if (current.owners.size > 0 || !current.wanted)
      return Promise.resolve(true);
    cancelDeferredRelease(current);
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        current.release = null;
        if (current.owners.size > 0) {
          resolve(true);
          return;
        }
        void this.close(workspaceId).then(resolve);
      }, RELEASE_GRACE_MS);
      current.release = { timer, resolve };
    });
  }

  async reconnect(
    workspaceId: string,
    viewerMounted: boolean,
    start: () => Promise<void> = () => this.acquire(workspaceId),
  ): Promise<boolean> {
    if (!viewerMounted) {
      // Recovery restores only a still-wanted intent; never restart a
      // desktop this client stopped (or never asked for) once its route ends.
      if (this.session(workspaceId).wanted) await start();
      return false;
    }
    const status = await this.refresh(workspaceId, true);
    return Boolean(status?.active && status.proxy_url);
  }
}

/**
 * Record a status report. A global active/viewer_held summary is explicitly
 * not this client's membership: the lease state counts only for `revision`.
 */
function recordStatus(
  current: ViewerSession,
  status: DesktopStatus,
  revision: number,
): StatusChange {
  const wasReady = isReady(current);
  current.status = status;
  const remoteRevision = status.revision;
  const state = status.viewer_lease_state;
  const epochChanged = Boolean(
    current.epoch && status.epoch && current.epoch !== status.epoch,
  );
  current.epoch = status.epoch ?? null;
  if (remoteRevision !== null && remoteRevision > current.revision) {
    current.revision = remoteRevision;
  }
  current.leaseState = remoteRevision === revision ? state : "unknown";
  return { wasReady, epochChanged, state, remoteRevision };
}

const ENDED_STATES = ["expired", "released"];

/**
 * A 202 start is only dispatch acknowledgement. It may have been rejected
 * while the previous revision was closing. Retry only after its terminal
 * tombstone is conclusively observed, with a newer revision and a bound.
 */
function needsRecovery(
  current: ViewerSession,
  change: StatusChange,
  revision: number,
): boolean {
  const { remoteRevision } = change;
  const olderEnded =
    remoteRevision !== null &&
    remoteRevision < revision &&
    ENDED_STATES.includes(change.state);
  return (
    change.epochChanged ||
    olderEnded ||
    ENDED_STATES.includes(current.leaseState)
  );
}

/** A held intent without a ready route gets a bounded readiness poll. */
function watchReadiness(
  current: ViewerSession,
  change: StatusChange,
  revision: number,
): void {
  if (isReady(current) || change.state !== "held") return;
  if (change.wasReady) {
    // A route can disappear after startup. Re-observe promptly without
    // reacquiring the already-held viewer intent.
    current.startAttempts = 0;
    startReadinessDeadline(current, revision);
  } else if (!current.startupDeadline) {
    // Preserve the bounded readiness poll even when this client begins
    // observing an intent that is already held.
    startReadinessDeadline(current, revision);
  }
}

/** Ask for the next revision of the intent; returns it. */
function beginIntent(current: ViewerSession): number {
  current.startAttempts += 1;
  current.observation += 1;
  current.revision += 1;
  current.wanted = true;
  current.connecting = true;
  current.leaseState = "unknown";
  current.error = null;
  scheduleStartupDeadline(current, current.revision);
  return current.revision;
}

/** Give the intent up locally; the tombstone is sent afterwards. */
function endIntent(current: ViewerSession): void {
  current.wanted = false;
  current.status = null;
  current.connecting = false;
  current.leaseState = "released";
  current.pending = null;
  current.observation += 1;
  current.startupDeadline = 0;
  cancelTimer(current);
  cancelStartupTimer(current);
}

function cancelDeferredRelease(current: ViewerSession): void {
  const release = current.release;
  if (!release) return;
  current.release = null;
  clearTimeout(release.timer);
  release.resolve(true);
}

/** Create the per-client registry of desktop viewer sessions. */
export function createDesktopViewerCoordinator(
  options: DesktopViewerCoordinatorOptions,
): DesktopViewerCoordinator {
  const registry = new DesktopViewerRegistry(options);
  // Plain functions: adapters export them on their own.
  return {
    viewerClientId: registry.viewerClientId,
    session: (workspaceId) => registry.session(workspaceId),
    snapshot: (workspaceId) => registry.snapshot(workspaceId),
    subscribe: (workspaceId, listener) =>
      registry.subscribe(workspaceId, listener),
    intent: (workspaceId) => registry.intent(workspaceId),
    refresh: (workspaceId, renew) => registry.refresh(workspaceId, renew),
    retain: (workspaceId, owner) => {
      registry.retain(workspaceId, owner);
    },
    acquire: (workspaceId, recovery) => registry.acquire(workspaceId, recovery),
    close: (workspaceId) => registry.close(workspaceId),
    release: (workspaceId, owner) => registry.release(workspaceId, owner),
    reconnect: (workspaceId, viewerMounted, start) =>
      registry.reconnect(workspaceId, viewerMounted, start),
  };
}

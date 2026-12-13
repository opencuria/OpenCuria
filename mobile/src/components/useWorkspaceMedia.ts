import { useCallback, useEffect, useState } from "react";
import { useContentStable } from "../ui/useContentStable";
import { useLatest } from "../ui/useLatest";
import {
  mediaLoadMode,
  type WorkspaceFileLink,
} from "@opencuria/chat-core/workspaceFiles";

/** A workspace media URI, optionally held until `release()`. */
type ResolvedChatMedia = string | { uri: string; release: () => void };

/** What a media element shows before its file loads. */
type ChatMediaPreview = Pick<WorkspaceFileLink, "size" | "thumbnailUrl">;

/**
 * Loads workspace media for chat views. With `describe`, media above the
 * autoload size wait for a tap (`mediaLoadMode`); `describe` resolving to
 * null (e.g. a copy saved offline) loads the file right away.
 */
export interface ChatMediaResolver {
  (path: string): Promise<ResolvedChatMedia>;
  describe?: (path: string) => Promise<ChatMediaPreview | null>;
}

export type WorkspaceMediaState =
  /** `preview` stays while a tapped file loads. */
  | { status: "loading"; preview?: ChatMediaPreview }
  | { status: "ready"; uri: string }
  /** Waits for `request(path)`, or cannot load at all. */
  | { status: "tap" | "too_large"; preview: ChatMediaPreview }
  | { status: "failed" };

/** A media element that shows its preview instead of its file. */
export interface MediaPlaceholderState {
  status: "tap" | "too_large" | "loading";
  preview: ChatMediaPreview;
}

/** The placeholder `state` shows, if any. */
export function placeholderState(
  state: WorkspaceMediaState | undefined,
): MediaPlaceholderState | null {
  if (state?.status === "tap" || state?.status === "too_large") return state;
  if (state?.status === "loading" && state.preview)
    return { status: "loading", preview: state.preview };
  return null;
}

/**
 * Delays before automatic retries of a failed read. Reads fail transiently
 * while the workspace (re)connects, a transfer times out or a file is still
 * being written; once these are spent, a tap retries.
 */
const MEDIA_RETRY_DELAYS_MS = [1_000, 2_000, 4_000, 8_000, 15_000];

interface Entry {
  state: WorkspaceMediaState;
  release?: (() => void) | undefined;
  failures: number;
  /** Ready files that the image view could not display. */
  displayFailures: number;
  timer?: ReturnType<typeof setTimeout> | undefined;
  /** Invalidates in-flight reads and timers of a superseded attempt. */
  attempt: number;
}

type Describe = NonNullable<ChatMediaResolver["describe"]>;

/**
 * Paths the user asked to load, per media source (one per workspace, server
 * and account) for the app session, so scrolled or reopened rows load them
 * again without asking. Every view of a requested path loads it.
 */
const requested = new WeakMap<
  Describe,
  { paths: Set<string>; listeners: Set<(path: string) => void> }
>();

function requestsOf(describe: Describe) {
  let entry = requested.get(describe);
  if (!entry) {
    entry = { paths: new Set(), listeners: new Set() };
    requested.set(describe, entry);
  }
  return entry;
}

const LOADING: WorkspaceMediaState = { status: "loading" };
const FAILED: WorkspaceMediaState = { status: "failed" };
const NONE: Record<string, WorkspaceMediaState> = {};

type MediaMap = Record<string, WorkspaceMediaState>;

/**
 * The leases of one media view: an entry per path, its loading attempts
 * with retries, and what to show. Plain state outside React; the hook
 * publishes `media()` after every change.
 */
class MediaLeases {
  private readonly entries = new Map<string, Entry>();
  scope: string;

  constructor(
    scope: string,
    private readonly resolver: () => ChatMediaResolver | undefined,
    private readonly publish: (scope: string, media: MediaMap) => void,
  ) {
    this.scope = scope;
  }

  /** Every path's current state, published with the scope it belongs to. */
  changed(): void {
    const media: MediaMap = {};
    for (const [path, entry] of this.entries) media[path] = entry.state;
    this.publish(this.scope, media);
  }

  /** Follows the wanted paths; a new scope releases every lease first. */
  sync(scope: string, wanted: Set<string> | null): void {
    if (this.scope !== scope) {
      this.scope = scope;
      this.releaseAll();
    }
    if (!wanted) {
      this.releaseAll();
      this.changed();
      return;
    }
    for (const [path, entry] of this.entries)
      if (!wanted.has(path)) {
        dispose(entry);
        this.entries.delete(path);
      }
    for (const path of wanted)
      if (!this.entries.has(path)) {
        const entry: Entry = {
          state: LOADING,
          failures: 0,
          displayFailures: 0,
          attempt: 0,
        };
        this.entries.set(path, entry);
        this.load(path, entry);
      }
    this.changed();
  }

  releaseAll(): void {
    for (const entry of this.entries.values()) dispose(entry);
    this.entries.clear();
  }

  /** A path requested anywhere loads in every view that waits for it. */
  requested(path: string): void {
    const entry = this.entries.get(path);
    if (entry?.state.status !== "tap") return;
    this.load(path, entry);
    this.changed();
  }

  retry(path: string): void {
    const entry = this.entries.get(path);
    if (entry?.state.status !== "failed") return;
    entry.failures = 0;
    entry.displayFailures = 0;
    this.load(path, entry);
    this.changed();
  }

  /** The view could not show a ready file: read it again, once. */
  displayFailed(path: string): void {
    const entry = this.entries.get(path);
    if (entry?.state.status !== "ready") return;
    entry.displayFailures += 1;
    const release = entry.release;
    entry.release = undefined;
    release?.();
    if (entry.displayFailures > 1) entry.state = FAILED;
    else this.load(path, entry);
    this.changed();
  }

  private load(path: string, entry: Entry): void {
    const attempt = ++entry.attempt;
    if (entry.timer) clearTimeout(entry.timer);
    entry.timer = undefined;
    const preview =
      entry.state.status === "tap" ? entry.state.preview : undefined;
    entry.state = preview ? { status: "loading", preview } : LOADING;
    const current = () =>
      this.entries.get(path) === entry && entry.attempt === attempt;
    this.read(path, entry, current).catch((error: unknown) => {
      if (current()) this.failed(path, entry, error);
    });
  }

  /** Waits for a tap above the autoload size, else reads the file. */
  private async read(
    path: string,
    entry: Entry,
    current: () => boolean,
  ): Promise<void> {
    const resolver = this.resolver();
    if (!resolver) throw new Error("Media resolver unavailable.");
    const { describe } = resolver;
    const link = describe ? await describe(path) : null;
    if (!current()) return;
    const mode =
      link && describe
        ? mediaLoadMode(link, requestsOf(describe).paths.has(path))
        : "auto";
    if (link && mode !== "auto") {
      entry.failures = 0;
      entry.state = {
        status: mode,
        preview: { size: link.size, thumbnailUrl: link.thumbnailUrl },
      };
      this.changed();
      return;
    }
    await this.resolve(path, entry, resolver, current);
  }

  private async resolve(
    path: string,
    entry: Entry,
    resolver: ChatMediaResolver,
    current: () => boolean,
  ): Promise<void> {
    const resolved = await resolver(path);
    const { uri, release } =
      typeof resolved === "string"
        ? { uri: resolved, release: undefined }
        : resolved;
    if (!current()) {
      release?.();
      return;
    }
    if (!uri) {
      release?.();
      throw new Error("The media file is unavailable.");
    }
    entry.release = release;
    entry.failures = 0;
    entry.state = { status: "ready", uri };
    this.changed();
  }

  /** Retries transient failures after a growing delay, then gives up. */
  private failed(path: string, entry: Entry, error: unknown): void {
    entry.failures += 1;
    const delay = isRetryable(error)
      ? MEDIA_RETRY_DELAYS_MS[entry.failures - 1]
      : undefined;
    if (delay === undefined) {
      entry.state = FAILED;
    } else {
      const attempt = entry.attempt;
      entry.timer = setTimeout(() => {
        entry.timer = undefined;
        if (this.entries.get(path) === entry && entry.attempt === attempt)
          this.load(path, entry);
      }, delay);
    }
    this.changed();
  }
}

function sameMedia(previous: MediaMap, next: MediaMap): boolean {
  const keys = Object.keys(next);
  return (
    keys.length === Object.keys(previous).length &&
    keys.every((key) => previous[key] === next[key])
  );
}

/** The leases of a view and the media states they last published. */
function useMediaLeases(scope: string, resolve: ChatMediaResolver | undefined) {
  const latestResolve = useLatest(resolve);
  // Published states carry their scope, so a new scope never shows old files.
  const [published, setPublished] = useState({ scope, media: NONE });
  const [leases] = useState(
    () =>
      new MediaLeases(scope, latestResolve, (nextScope, media) => {
        setPublished((previous) =>
          previous.scope === nextScope && sameMedia(previous.media, media)
            ? previous
            : {
                scope: nextScope,
                media: Object.keys(media).length ? media : NONE,
              },
        );
      }),
  );
  useEffect(
    () => () => {
      leases.releaseAll();
    },
    [leases],
  );
  return { leases, published };
}

/**
 * Load workspace media for the given paths while `active`, retrying failed
 * reads. Each path keeps one lease; leases are released when a path goes
 * away, the row becomes inactive, the scope changes or on unmount.
 */
export function useWorkspaceMedia({
  paths,
  resolve,
  scope,
  active,
}: {
  paths: readonly string[];
  resolve?: ChatMediaResolver | undefined;
  scope: string;
  active: boolean;
}): {
  media: Record<string, WorkspaceMediaState>;
  /** Read a failed path again. */
  retry: (path: string) => void;
  /** Load a path above the autoload size; remembered for the session. */
  request: (path: string) => void;
  /** The view could not show a ready file (e.g. it was evicted): read again once. */
  reportDisplayError: (path: string) => void;
} {
  const describe = resolve?.describe;
  const { leases, published } = useMediaLeases(scope, resolve);
  const enabled = active && Boolean(resolve);
  // A new array with the same paths changes nothing.
  const wanted = useContentStable(paths);
  useEffect(() => {
    leases.sync(scope, enabled ? new Set(wanted) : null);
  }, [enabled, leases, scope, wanted]);
  // A path requested anywhere loads in every view that waits for it.
  useEffect(() => {
    if (!describe) return;
    const { listeners } = requestsOf(describe);
    const onRequest = (path: string) => {
      leases.requested(path);
    };
    listeners.add(onRequest);
    return () => {
      listeners.delete(onRequest);
    };
  }, [describe, leases]);
  const retry = useCallback(
    (path: string) => {
      leases.retry(path);
    },
    [leases],
  );
  const request = useCallback(
    (path: string) => {
      if (!describe) return;
      const requests = requestsOf(describe);
      if (requests.paths.has(path)) return;
      requests.paths.add(path);
      for (const listener of [...requests.listeners]) listener(path);
    },
    [describe],
  );
  const reportDisplayError = useCallback(
    (path: string) => {
      leases.displayFailed(path);
    },
    [leases],
  );
  return {
    media: enabled && published.scope === scope ? published.media : NONE,
    retry,
    request,
    reportDisplayError,
  };
}

function dispose(entry: Entry): void {
  entry.attempt += 1;
  if (entry.timer) clearTimeout(entry.timer);
  entry.timer = undefined;
  const release = entry.release;
  entry.release = undefined;
  release?.();
}

/** Errors may opt out of automatic retries with `retryable: false`. */
function isRetryable(error: unknown): boolean {
  return !(
    typeof error === "object" &&
    error !== null &&
    (error as { retryable?: unknown }).retryable === false
  );
}

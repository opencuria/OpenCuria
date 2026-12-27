/** Contracts of `ChatTimelineController`: snapshots, ranges, requests and ports. */
import type { HarnessMessage, HarnessPart, HarnessSession } from "./harness";

export interface ChatTimelineSnapshot {
  messages: HarnessMessage[];
  /** Messages preceding the returned ones. */
  older_count: number;
}

/**
 * Messages one request returns, by message position: the newest `limit` of
 * the range from `since` (inclusive) up to `before` (exclusive).
 */
export interface TimelineRange {
  limit?: number;
  before?: number;
  since?: number;
}

export interface TimelineRequest<T> {
  /** Navigation/auth identity. Different contexts never share a request. */
  context?: string;
  variant?: string;
  isCurrent?: () => boolean;
  /** A terminal event requires a snapshot requested after the existing flight. */
  refreshAfterExisting?: boolean;
  /** Reload every message even when a range would do. */
  full?: boolean;
  /** Capture request-scoped metadata before transport starts. */
  onSnapshot?: (snapshot: T) => void | Promise<void>;
  prepare?: () => (snapshot: T) => void | Promise<void>;
}

export interface ChatTimelinePorts<T extends ChatTimelineSnapshot> {
  load: (sessionId: string, range?: TimelineRange) => Promise<T>;
  loadDetail?: (sessionId: string, partId: string) => Promise<HarnessPart>;
  read: (sessionId: string) => HarnessMessage[] | undefined;
  write: (sessionId: string, messages: HarnessMessage[]) => void;
  /** Known sessions of the open scope: current status and parent lineage. */
  sessions: () => HarnessSession[];
  onError?: (error: unknown, sessionId: string) => void;
  onSettled?: () => void;
  /** Sessions the adapter still shows or waits on: selection, gates, todo fetches. */
  retainedSessionIds: () => Iterable<string | null | undefined>;
  forget: (sessionId: string) => void;
  /** Vue passes toRaw so identity accounting does not depend on proxies. */
  unwrap?: (value: object) => object;
  detailLimit?: number;
  transcriptLimit?: number;
  transcriptBudgetBytes?: number;
  /**
   * Opt in to ranged loading: a chat opens with its newest `tailLimit`
   * messages, the rest follows in `backfill` pages, and a reload asks only for
   * the messages that can have changed. Without it every load is complete.
   */
  tailLimit?: number;
  /** Messages per backfill page; defaults to 100. */
  pageLimit?: number;
  /** Older messages were added to a transcript outside a fetch. */
  onChange?: (sessionId: string) => void;
}

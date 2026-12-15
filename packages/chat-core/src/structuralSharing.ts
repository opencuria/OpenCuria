/** Structural sharing of immutable JSON-like snapshots. */
import { isRecord } from "./records";

/** Picks the previous item an array item is compared with (e.g. by id). */
export type ShareKey = (item: unknown) => unknown;

function sharedArray(
  previous: unknown[],
  next: unknown[],
  keyOf: ShareKey | undefined,
): unknown[] {
  const byKey = keyOf
    ? new Map(previous.map((item) => [keyOf(item), item]))
    : null;
  let same = previous.length === next.length;
  const out = next.map((item, index) => {
    const key = keyOf?.(item);
    const candidate = key === undefined ? previous[index] : byKey?.get(key);
    const shared = shareEqual(candidate, item, keyOf);
    if (shared !== previous[index]) same = false;
    return shared;
  });
  return same ? previous : out;
}

function sharedRecord(
  previous: Record<string, unknown>,
  next: Record<string, unknown>,
  keyOf: ShareKey | undefined,
): Record<string, unknown> {
  const keys = Object.keys(next);
  let same = keys.length === Object.keys(previous).length;
  const out: Record<string, unknown> = {};
  for (const key of keys) {
    const shared = shareEqual(previous[key], next[key], keyOf);
    if (shared !== previous[key] || !(key in previous)) same = false;
    out[key] = shared;
  }
  return same ? previous : out;
}

/**
 * `next` with every part that deep-equals its counterpart in `previous`
 * replaced by the previous value; all of `previous` when nothing changed.
 * Unchanged parts keep their identity, so renderers can skip them. Array
 * items are compared by `keyOf` when it gives a key, else by position.
 */
export function shareEqual<T>(previous: unknown, next: T, keyOf?: ShareKey): T {
  if (previous === next) return next;
  if (Array.isArray(previous) && Array.isArray(next))
    return sharedArray(previous, next, keyOf) as T;
  if (isRecord(previous) && isRecord(next))
    return sharedRecord(previous, next, keyOf) as T;
  return next;
}

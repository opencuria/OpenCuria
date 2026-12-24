/**
 * Checked access to list items whose presence the caller guarantees (an
 * invariant of the data, e.g. a parsed cron field always has a value). A
 * violation throws instead of yielding `undefined`. Lists of defined values
 * only: an `undefined` item counts as missing.
 */

/** The item at `index`; throws a RangeError when there is none. */
export function itemAt<T>(items: readonly T[], index: number): T {
  const item = items[index];
  if (item === undefined)
    throw new RangeError(`No item at index ${String(index)}`);
  return item;
}

/** The last item, or undefined for an empty list (no `Array#at` in ES2021). */
export function lastItem<T>(items: readonly T[]): T | undefined {
  return items[items.length - 1];
}

/** The last matching item; looks from the end (no `Array#findLast` in ES2021). */
export function findLastItem<T>(
  items: readonly T[],
  matches: (item: T) => boolean,
): T | undefined {
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = itemAt(items, index);
    if (matches(item)) return item;
  }
  return undefined;
}

/** The first and the last item of a non-empty list. */
export function firstAndLast<T>(items: readonly T[]): [first: T, last: T] {
  return [itemAt(items, 0), itemAt(items, items.length - 1)];
}

/** Each item with the one before it (none for lists shorter than two). */
export function consecutivePairs<T>(
  items: readonly T[],
): [previous: T, current: T][] {
  return items
    .slice(1)
    .map((current, index) => [itemAt(items, index), current]);
}

/**
 * Narrowing expectations for tests on both runners (Vitest and Jest), free of
 * React Native imports: the test fails with a message instead of going on with
 * a missing value.
 */

/** `value`, which the test needs to be there. */
export function present<T>(value: T | null | undefined, what = "a value"): T {
  if (value === null || value === undefined)
    throw new Error(`Expected ${what}.`);
  return value;
}

/** The item at `index`; the test fails when there is none. */
export function nth<T>(items: readonly T[], index: number): T {
  return present(items[index], `an item at ${String(index)}`);
}

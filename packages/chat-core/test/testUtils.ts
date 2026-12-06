import { assert } from "vitest";

/** `value`, failing the test when it is null or undefined. */
export function present<T>(value: T | null | undefined, what = "value"): T {
  assert.exists(value, `Missing ${what}`);
  return value;
}

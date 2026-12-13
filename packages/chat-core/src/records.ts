/** Narrowing of untyped values (wire payloads, parsed JSON). */

/** A non-null object that is not an array, e.g. a parsed JSON object. */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

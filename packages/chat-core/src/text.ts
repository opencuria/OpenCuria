/** Text helpers for values where an empty string means "not given". */

/** The text, or undefined when it is empty or absent. */
export function nonEmpty(value: string | null | undefined): string | undefined {
  if (!value) return undefined;
  return value;
}

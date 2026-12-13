/**
 * Records keyed by id that the stores use as lookup tables. Entries leave a
 * record by replacing it with a filtered copy (Vue tracks the replacement),
 * never by `delete`.
 */

/** A copy of `record` with the entries `keep` accepts. */
export function filterRecord<T>(
  record: Readonly<Record<string, T>>,
  keep: (value: T, key: string) => boolean,
): Record<string, T> {
  return Object.fromEntries(Object.entries(record).filter(([key, value]) => keep(value, key)))
}

/** A copy of `record` without `keys`. */
export function omitKeys<T>(
  record: Readonly<Record<string, T>>,
  ...keys: readonly string[]
): Record<string, T> {
  const omitted = new Set(keys)
  return filterRecord(record, (_value, key) => !omitted.has(key))
}

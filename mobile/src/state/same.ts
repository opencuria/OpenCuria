/** Equality of immutable data, where unchanged parts keep their identity. */

/** Whether two lists have the same items in the same order. */
export function sameItems<T>(
  left: readonly T[],
  right: readonly T[],
  same: (left: T, right: T) => boolean = Object.is,
): boolean {
  if (left === right) return true;
  if (left.length !== right.length) return false;
  return left.every((item, index) => {
    const other = right[index];
    return other !== undefined && same(item, other);
  });
}

/** Whether two objects hold the same values (not compared deeply). */
export function sameFields<T extends object>(left: T, right: T): boolean {
  if (left === right) return true;
  const keys = Object.keys(right) as (keyof T)[];
  return (
    Object.keys(left).length === keys.length &&
    keys.every((key) => Object.is(left[key], right[key]))
  );
}

/**
 * `T` without `undefined` values: keys that may hold `undefined` become
 * optional keys without it, every other key stays as it is.
 */
type DefinedProps<T> = {
  [K in keyof T as undefined extends T[K] ? K : never]?: Exclude<
    T[K],
    undefined
  >;
} & {
  [K in keyof T as undefined extends T[K] ? never : K]: T[K];
};

/**
 * Drop the keys whose value is `undefined`.
 *
 * Library components (`@expo/ui`, React Native) declare optional props
 * without `| undefined`; React reads an absent prop and an `undefined` one
 * the same way, so forwarding an optional value this way changes nothing.
 */
export function definedProps<T extends object>(props: T): DefinedProps<T>;
export function definedProps(props: object): object {
  return Object.fromEntries(
    Object.entries(props).filter(([, value]) => value !== undefined),
  );
}

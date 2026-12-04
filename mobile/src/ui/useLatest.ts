import { useCallback, useLayoutEffect, useRef } from "react";

/**
 * A stable function that returns the latest `value`, for callbacks that run
 * later (gestures, timers, native bar items) and must not call a handler of
 * an older render. The value is refreshed after each commit, so call it in
 * callbacks, not during render.
 */
export function useLatest<T>(value: T): () => T {
  const latest = useRef(value);
  useLayoutEffect(() => {
    latest.current = value;
  });
  return useCallback(() => latest.current, []);
}

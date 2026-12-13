import { useEffect } from "react";
import { useLatest } from "../ui/useLatest";

/**
 * Calls `poll` every `intervalMs` while `enabled` and the page is mounted;
 * a slow request delays the next one instead of overlapping it.
 */
export function usePolling(
  poll: () => unknown,
  intervalMs: number,
  enabled = true,
): void {
  const latest = useLatest(poll);
  useEffect(() => {
    if (!enabled) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let active = true;
    const tick = async () => {
      try {
        await latest()();
      } catch {
        /* The page shows its own load errors. */
      }
      if (active) schedule();
    };
    const schedule = () => {
      timer = setTimeout(() => {
        void tick();
      }, intervalMs);
    };
    schedule();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [intervalMs, enabled, latest]);
}

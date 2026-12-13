import { useEffect } from "react";
import { AppState } from "react-native";
import { useLatest } from "../ui/useLatest";

/**
 * Reloads when the app returns to the foreground, e.g. after finishing an
 * OAuth connection in the browser.
 */
export function useForegroundReload(reload: () => unknown): void {
  const latest = useLatest(reload);
  useEffect(() => {
    const subscription = AppState.addEventListener("change", (state) => {
      if (state === "active") void latest()();
    });
    return () => {
      subscription.remove();
    };
  }, [latest]);
}

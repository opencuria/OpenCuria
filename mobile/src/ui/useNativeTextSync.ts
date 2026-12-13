import { useEffect, useRef } from "react";

/** The writable side of a native text state (`useNativeState`). */
interface NativeText {
  set: (value: string) => void;
}

/**
 * Keeps a native text state that the native field owns in step with a
 * controlled value: a change from outside (reset, prefill) replaces the native
 * text, while the user's own edits are reported and never written back, so
 * the cursor stays where it is. Returns the field's change handler.
 */
export function useNativeTextSync(
  text: NativeText,
  value: string,
  onChange: (value: string) => void,
): (value: string) => void {
  const latest = useRef(value);
  useEffect(() => {
    if (value !== latest.current) {
      latest.current = value;
      text.set(value);
    }
  }, [value, text]);
  return (next: string) => {
    latest.current = next;
    onChange(next);
  };
}

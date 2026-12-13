import { useState } from "react";

/**
 * The value of the latest render whose content (by its JSON) changed: hosts
 * often pass a fresh copy with the same content, which should not count as a
 * change for effects and memos.
 */
export function useContentStable<T>(value: T): T {
  const key = JSON.stringify(value);
  const [stable, setStable] = useState({ key, value });
  if (stable.key !== key) setStable({ key, value });
  return stable.key === key ? stable.value : value;
}

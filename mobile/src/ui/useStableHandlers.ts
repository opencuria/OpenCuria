import { useMemo } from "react";
import { useLatest } from "./useLatest";

type Handler = (...args: never[]) => void;
type Handlers = Record<string, Handler | undefined>;

/**
 * Event handlers that stay the same between renders and call the latest
 * ones, so a memoized component that gets them renders again only with its
 * data. A handler that is `undefined` stays so.
 */
export function useStableHandlers<H extends Handlers>(handlers: H): H {
  const latest = useLatest<Handlers>(handlers);
  const names = Object.keys(handlers)
    .filter((name) => handlers[name])
    .join(" ");
  return useMemo(() => {
    const stable: Handlers = {};
    for (const name of names.split(" "))
      stable[name] = (...args) => latest()[name]?.(...args);
    // Every handler of `handlers` is there under its own name.
    return stable as H;
  }, [names, latest]);
}

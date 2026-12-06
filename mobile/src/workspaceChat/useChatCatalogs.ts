import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";

import { useLatest } from "../ui/useLatest";
import { ChatCatalogStore, type CatalogClient } from "./chatCatalogs";

/**
 * Engines, model catalogs, agent defaults and recent models of the account
 * (empty for a new client until they load). `loadCatalogs` does nothing
 * offline and ignores results of an older client or request.
 */
export function useChatCatalogs(
  client: { harness: CatalogClient } | null,
  offline: boolean,
) {
  const store = useMemo(
    () => new ChatCatalogStore(client?.harness ?? null),
    [client],
  );
  const state = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  );
  const isOffline = useLatest(offline);
  useEffect(() => {
    store.start();
    return () => {
      store.stop();
    };
  }, [store]);

  const loadCatalogs = useCallback(async () => {
    if (!isOffline()) await store.load();
  }, [store, isOffline]);
  /** Settings changed providers, models or agent defaults. */
  const reloadCatalogs = useCallback(() => {
    void loadCatalogs();
  }, [loadCatalogs]);

  return { ...state, loadCatalogs, reloadCatalogs };
}

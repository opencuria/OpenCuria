import { useCallback, useEffect, useSyncExternalStore } from "react";

import type { RealtimeClient } from "@opencuria/client/realtime";
import type { ChatNavigator } from "./chatNavigator";
import type {
  OverviewContext,
  WorkspaceOverviewStore,
} from "./workspaceOverview";
import { workspaceScopeKey } from "./workspaceSelection";

/** Realtime events reload the lists after this quiet time. */
const RELOAD_DELAY_MS = 180;

/** The realtime events the lists follow. */
type OverviewRealtime = Pick<
  RealtimeClient,
  "subscribeWorkspace" | "on" | "onReconnect"
>;

interface OverviewInput {
  /** The account's lists (a store per client). */
  store: Pick<
    WorkspaceOverviewStore,
    "subscribe" | "getSnapshot" | "start" | "stop" | "load" | "update"
  >;
  /** The client's realtime connection; none while signed out. */
  realtime: OverviewRealtime | null;
  navigator: Pick<ChatNavigator, "workspaceId">;
  /** The app companion's workspace: the lists follow only its events. */
  lockedWorkspaceId: string | null;
  /** The latest offline state, saved account and lock. */
  context: () => OverviewContext;
  setError: (error: string | null) => void;
  /** Reloads the model catalogs after a reconnect. */
  loadCatalogs: () => Promise<void>;
}

interface UpdatesInput extends Pick<
  OverviewInput,
  "navigator" | "setError" | "loadCatalogs"
> {
  realtime: OverviewRealtime;
  scopeKey: string;
  reload: () => void;
}

/** Follows the listed workspaces' realtime events; changes reload the lists. */
function followUpdates({
  realtime,
  scopeKey,
  navigator,
  setError,
  reload,
  loadCatalogs,
}: UpdatesInput): () => void {
  const releases = scopeKey
    ? scopeKey.split("\0").map((id) => realtime.subscribeWorkspace(id))
    : [];
  let timer: ReturnType<typeof setTimeout> | undefined;
  const schedule = () => {
    clearTimeout(timer);
    timer = setTimeout(reload, RELOAD_DELAY_MS);
  };
  const detach = [
    realtime.on("harness.conversations_changed", schedule),
    realtime.on("workspace:status_changed", schedule),
    realtime.on("workspace:operation_changed", schedule),
    // A changed share adds, removes or limits workspaces and their chats.
    realtime.on("workspace:sharing_changed", schedule),
    realtime.on("runner:online", schedule),
    realtime.on("runner:offline", schedule),
    realtime.on("workspace:error", (event) => {
      if (event.workspace_id === navigator.workspaceId) setError(event.error);
      schedule();
    }),
    realtime.onReconnect(() => {
      schedule();
      void loadCatalogs();
    }),
  ];
  return () => {
    clearTimeout(timer);
    for (const release of [...detach, ...releases]) release();
  };
}

/**
 * Workspaces, conversations and skills of the account, live from the server
 * or, offline, as saved on this device. Loading picks
 * the workspace to show when none (or a gone one) is shown and starts its
 * navigation; workspace and conversation changes reload the lists.
 */
export function useWorkspaceOverview(input: OverviewInput) {
  const { store, realtime, navigator, context, setError, loadCatalogs } = input;
  const state = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  );
  useEffect(() => {
    store.start();
    return () => {
      store.stop();
    };
  }, [store]);
  const loadOverview = useCallback(
    (background = false) => store.load(context, background),
    [store, context],
  );
  const refreshWorkspaces = useCallback(
    () => loadOverview(true),
    [loadOverview],
  );

  const scopeKey = workspaceScopeKey(state.workspaces, input.lockedWorkspaceId);
  useEffect(() => {
    if (!realtime) return;
    return followUpdates({
      realtime,
      scopeKey,
      navigator,
      setError,
      loadCatalogs,
      reload: () => void refreshWorkspaces(),
    });
  }, [
    realtime,
    scopeKey,
    navigator,
    setError,
    loadCatalogs,
    refreshWorkspaces,
  ]);

  return {
    ...state,
    setWorkspaces: store.update,
    loadOverview,
    refreshWorkspaces,
  };
}

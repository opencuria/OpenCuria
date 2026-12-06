import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { ScheduledTask } from "@opencuria/chat-core/scheduledTasks";
import { RemoteList } from "../state/remoteList";
import { errorText } from "../workspaces/workspaceOperations";

/** Session events precede some ledger writes; let a dispatch settle first. */
const EVENT_SETTLE_MS = 250;

export interface ScheduledTasksState {
  tasks: ScheduledTask[];
  /** The list has been fetched once for this server and organization. */
  loaded: boolean;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
  /** Apply a task the server just returned. */
  upsert: (task: ScheduledTask) => void;
  remove: (taskId: string) => void;
}

/** The current time, refreshed periodically so relative labels stay true. */
export function useNow(intervalMs = 30_000): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => {
      setNow(new Date());
    }, intervalMs);
    return () => {
      clearInterval(timer);
    };
  }, [intervalMs]);
  return now;
}

function sorted(tasks: ScheduledTask[]): ScheduledTask[] {
  return [...tasks].sort((a, b) => a.next_run_at.localeCompare(b.next_run_at));
}

/**
 * The signed-in user's scheduled tasks for one server and organization. The
 * list follows run and conversation events of the subscribed workspaces and
 * reconnects; a newer request or a local change supersedes older responses.
 */
export function useScheduledTasks(
  client: OpenCuriaClient | null,
  scopeKey: string,
): ScheduledTasksState {
  const store = useMemo(
    () =>
      new RemoteList<ScheduledTask>(
        scopeKey,
        client ? () => client.scheduledTasks.list().then(sorted) : null,
        (cause) => errorText(cause, "Check your connection and try again."),
      ),
    [client, scopeKey],
  );
  const list = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  );
  const refresh = useCallback(() => store.refresh(), [store]);

  useEffect(() => {
    if (!client) return;
    void store.refresh();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const settle = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => void store.refresh(), EVENT_SETTLE_MS);
    };
    const detach = [
      client.realtime.on("harness.session_status", settle),
      client.realtime.on("harness.conversations_changed", settle),
      client.realtime.onReconnect(settle),
    ];
    return () => {
      store.invalidate();
      if (timer) clearTimeout(timer);
      for (const off of detach) off();
    };
  }, [client, store]);

  // A response already in flight predates a local change.
  const upsert = useCallback(
    (task: ScheduledTask) => {
      store.supersede((rows) =>
        sorted([...rows.filter((row) => row.id !== task.id), task]),
      );
    },
    [store],
  );
  const remove = useCallback(
    (taskId: string) => {
      store.supersede((rows) => rows.filter((row) => row.id !== taskId));
    },
    [store],
  );

  return {
    tasks: list.items,
    loaded: list.loaded,
    loading: list.loading,
    error: list.error,
    refresh,
    upsert,
    remove,
  };
}

import { useEffect, type RefObject } from "react";
import { AppState, type AppStateStatus } from "react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { AuthUser } from "@opencuria/client/types/account";
import { isUnreachable, watchNetwork } from "../../offline/connectivity";

/** Offline, reconnecting is tried after these delays (the last one repeats). */
const RECONNECT_DELAYS_MS = [5_000, 10_000, 20_000, 30_000, 60_000];
/** A dropped live connection gets this long to come back before a check. */
const DISCONNECT_GRACE_MS = 5_000;

/**
 * Foreground and connectivity handling of the session: realtime follows the
 * app state, offline sessions keep trying to reconnect, and an online
 * session that loses the server switches to what this device saved.
 */
export function useConnectivity({
  client,
  offline,
  setOffline,
  offlineRef,
  userRef,
  clientRef,
  generationRef,
  reconnectRef,
  foregroundRefreshersRef,
}: {
  client: OpenCuriaClient | null;
  offline: boolean;
  setOffline: (value: boolean) => void;
  offlineRef: RefObject<boolean>;
  userRef: RefObject<AuthUser | null>;
  clientRef: RefObject<OpenCuriaClient | null>;
  generationRef: RefObject<number>;
  /** Checks whether the server answers again and goes back online. */
  reconnectRef: RefObject<() => Promise<void>>;
  foregroundRefreshersRef: RefObject<Set<() => void | Promise<void>>>;
}): void {
  useEffect(() => {
    const handleAppState = (next: AppStateStatus) => {
      const activeClient = clientRef.current;
      if (!activeClient) return;
      if (next === "active") {
        activeClient.realtime.setActive(true);
        if (offlineRef.current) {
          void reconnectRef.current();
          return;
        }
        for (const refresh of [...foregroundRefreshersRef.current]) {
          try {
            void Promise.resolve(refresh()).catch(() => undefined);
          } catch {
            /* Retry on next foreground. */
          }
        }
      } else if (next === "background" || next === "inactive") {
        activeClient.realtime.setActive(false);
      }
    };
    const subscription = AppState.addEventListener("change", handleAppState);
    return () => {
      subscription.remove();
    };
  }, []);

  // Offline: reconnect after a while, as soon as the network returns or the
  // live connection gets through.
  useEffect(() => {
    if (!offline || !client) return;
    let active = true;
    let attempt = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      if (timer) clearTimeout(timer);
      const delay =
        RECONNECT_DELAYS_MS[Math.min(attempt, RECONNECT_DELAYS_MS.length - 1)];
      timer = setTimeout(() => {
        attempt += 1;
        void reconnectRef.current().finally(() => {
          if (active && offlineRef.current) schedule();
        });
      }, delay);
    };
    schedule();
    const now = () => {
      attempt = 0;
      void reconnectRef.current();
      schedule();
    };
    const stopNetwork = watchNetwork((connected) => {
      if (connected) now();
    });
    const stopConnect = client.realtime.on("connect", now);
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
      stopNetwork();
      stopConnect();
    };
  }, [offline, client]);

  // Online: losing the network, or a live connection that stays down while
  // the server no longer answers, switches to what this device saved.
  useEffect(() => {
    if (offline || !client) return;
    const generation = generationRef.current;
    const goOffline = () => {
      if (
        generation === generationRef.current &&
        userRef.current &&
        !offlineRef.current
      )
        setOffline(true);
    };
    let timer: ReturnType<typeof setTimeout> | undefined;
    const check = async () => {
      if (
        AppState.currentState !== "active" ||
        client.realtime.isConnected ||
        !userRef.current
      )
        return;
      try {
        await client.auth.me();
      } catch (cause) {
        if (isUnreachable(cause) && !client.realtime.isConnected) goOffline();
      }
    };
    const stopNetwork = watchNetwork((connected) => {
      if (!connected) goOffline();
    });
    const detach = [
      client.realtime.on("disconnect", () => {
        if (timer) clearTimeout(timer);
        timer = setTimeout(() => void check(), DISCONNECT_GRACE_MS);
      }),
      client.realtime.on("connect", () => {
        if (timer) clearTimeout(timer);
      }),
    ];
    return () => {
      if (timer) clearTimeout(timer);
      stopNetwork();
      detach.forEach((off) => {
        off();
      });
    };
  }, [offline, client, setOffline]);
}

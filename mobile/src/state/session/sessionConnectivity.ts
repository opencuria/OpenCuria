import { useEffect, type RefObject } from "react";
import { AppState, type AppStateStatus } from "react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { AuthUser } from "@opencuria/client/types/account";
import { isUnreachable, watchNetwork } from "../../offline/connectivity";
import { inForegroundFor, watchForeground } from "../../platform/foreground";

/** Offline, reconnecting is tried after these delays (the last one repeats). */
const RECONNECT_DELAYS_MS = [5_000, 10_000, 20_000, 30_000, 60_000];
/** On screen, a dropped live connection gets this long to return before a check. */
const DISCONNECT_GRACE_MS = 5_000;

interface ConnectivityInputs {
  client: OpenCuriaClient | null;
  offline: boolean;
  setOffline: (value: boolean) => void;
  offlineRef: RefObject<boolean>;
  userRef: RefObject<AuthUser | null>;
  clientRef: RefObject<OpenCuriaClient | null>;
  generationRef: RefObject<number>;
  /** Checks whether the server answers again and goes back online. */
  reconnect: () => Promise<void>;
  foregroundRefreshersRef: RefObject<Set<() => void | Promise<void>>>;
}

/**
 * Foreground and connectivity handling of the session: realtime follows the
 * app state, offline sessions keep trying to reconnect, and an online
 * session that loses the server switches to what this device saved.
 */
export function useConnectivity(inputs: ConnectivityInputs): void {
  useForegroundRealtime(inputs);
  useOfflineReconnect(inputs);
  useOnlineWatch(inputs);
}

/** Realtime is live only in the foreground, which also refreshes or reconnects. */
function useForegroundRealtime({
  clientRef,
  offlineRef,
  reconnect,
  foregroundRefreshersRef,
}: ConnectivityInputs): void {
  useEffect(() => {
    const handleAppState = (next: AppStateStatus) => {
      const activeClient = clientRef.current;
      if (!activeClient) return;
      if (next === "background" || next === "inactive")
        activeClient.realtime.setActive(false);
      if (next !== "active") return;
      activeClient.realtime.setActive(true);
      if (offlineRef.current) {
        void reconnect();
        return;
      }
      for (const refresh of [...foregroundRefreshersRef.current]) {
        try {
          void Promise.resolve(refresh()).catch(() => undefined);
        } catch {
          /* Retry on next foreground. */
        }
      }
    };
    const subscription = AppState.addEventListener("change", handleAppState);
    return () => {
      subscription.remove();
    };
  }, [clientRef, foregroundRefreshersRef, offlineRef, reconnect]);
}

/**
 * Offline: reconnect after a while, as soon as the network returns or the
 * live connection gets through.
 */
function useOfflineReconnect({
  client,
  offline,
  offlineRef,
  reconnect,
}: ConnectivityInputs): void {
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
        void reconnect().finally(() => {
          if (active && offlineRef.current) schedule();
        });
      }, delay);
    };
    schedule();
    const now = () => {
      attempt = 0;
      void reconnect();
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
  }, [offline, client, offlineRef, reconnect]);
}

/**
 * Online: losing the network, or a live connection that stays down while
 * the server no longer answers, switches to what this device saved.
 */
function useOnlineWatch({
  client,
  offline,
  setOffline,
  offlineRef,
  userRef,
  generationRef,
}: ConnectivityInputs): void {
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
    let cancelCheck: (() => void) | undefined;
    /** Read on each call: the connection changes while the check waits. */
    const connected = () => client.realtime.isConnected;
    const check = async () => {
      if (connected() || !userRef.current) return;
      const foreground = watchForeground();
      try {
        await client.auth.me();
      } catch (cause) {
        if (!isUnreachable(cause) || connected()) return;
        // The system may have cut the request; the server is asked once more.
        if (foreground.wasAway()) checkSoon();
        else goOffline();
      } finally {
        foreground.stop();
      }
    };
    const checkSoon = () => {
      cancelCheck?.();
      cancelCheck = inForegroundFor(DISCONNECT_GRACE_MS, () => void check());
    };
    const stopNetwork = watchNetwork((connected) => {
      if (!connected) goOffline();
    });
    const detach = [
      client.realtime.on("disconnect", checkSoon),
      client.realtime.on("connect", () => cancelCheck?.()),
    ];
    return () => {
      cancelCheck?.();
      stopNetwork();
      for (const off of detach) off();
    };
  }, [offline, client, setOffline, generationRef, offlineRef, userRef]);
}

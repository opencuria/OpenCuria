import React, {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import Constants from "expo-constants";
import { useSession } from "../state/session/SessionContext";
import { readWhenUnlocked } from "../platform/keychainLock";
import {
  NotificationController,
  type NotificationState,
  type PreferenceStorage,
} from "./controller";
import { nativeNotifications } from "./native";
import { liveActivities } from "./liveActivity";
import { createPushProxy } from "./pushProxy";
import type { SentRun } from "./sentRun";
import { NotificationStorage } from "./storage";

/** Fixed at build time in app.config.ts; must match the server's PUSH_PROXY_URL. */
const configuredProxyUrl: unknown =
  Constants.expoConfig?.extra?.["pushProxyUrl"];
const pushProxy = createPushProxy(
  typeof configuredProxyUrl === "string" ? configuredProxyUrl : "",
);

const empty: NotificationState = {
  ready: false,
  busy: false,
  notifications: false,
  liveActivities: false,
  liveActivityStarts: false,
  permission: "denied",
  capabilities: null,
  availability: null,
  error: null,
  target: null,
};
const Context = createContext<{
  controller: NotificationController | null;
  state: NotificationState;
}>({ controller: null, state: empty });

/**
 * Waits for the phone to be unlocked: iOS starts the app in the background on
 * a locked phone when the server starts a Live Activity.
 */
function unlockedStorage(scope: string): PreferenceStorage {
  const storage = new NotificationStorage(scope);
  return {
    load: (signal) => readWhenUnlocked(() => storage.load(), signal),
    save: (preferences) => storage.save(preferences),
  };
}

/**
 * The notification controller of the signed-in account and organization, or
 * null offline (there is no server to register this device with).
 */
function useNotificationController(): NotificationController | null {
  const { client, session, user, offline } = useSession();
  const userId = user?.id;
  const organizationId = session?.organizationId;
  const serverUrl = session?.serverUrl ?? "";
  return useMemo(() => {
    if (!client || userId === undefined || !organizationId || offline)
      return null;
    return new NotificationController({
      client,
      organizationId,
      storage: unlockedStorage(
        `${serverUrl}:${String(userId)}:${organizationId}`,
      ),
      native: nativeNotifications,
      activities: liveActivities,
      pushProxy,
    });
  }, [client, userId, organizationId, serverUrl, offline]);
}

/** The mounted controller, for React roots without a `NotificationProvider`. */
let mounted: NotificationController | null = null;

/** Shows a run at once whose message is on its way (`controller.runSent`). */
export function runSent(run: SentRun, request: Promise<unknown>): void {
  mounted?.runSent(run, request);
}

/**
 * Runs a controller while it is mounted. A controller remounted in the same
 * tick (React strict mode, provider moves) is kept; the last unmount
 * disposes it.
 */
function useControllerLifecycle(controller: NotificationController | null) {
  const { registerResource, registerSignOutCleanup } = useSession();
  const [mounts] = useState(
    () => new WeakMap<NotificationController, number>(),
  );
  useEffect(() => {
    if (!controller) return;
    mounts.set(controller, (mounts.get(controller) ?? 0) + 1);
    const unregisterResource = registerResource(() => {
      controller.dispose();
    });
    const unregisterCleanup = registerSignOutCleanup({
      run: () => controller.revoke(),
      undo: () => {
        controller.restore();
      },
    });
    void controller.start();
    mounted = controller;
    return () => {
      if (mounted === controller) mounted = null;
      unregisterCleanup();
      unregisterResource();
      mounts.set(controller, (mounts.get(controller) ?? 1) - 1);
      queueMicrotask(() => {
        if (!mounts.get(controller)) controller.dispose();
      });
    };
  }, [controller, mounts, registerResource, registerSignOutCleanup]);
}

/** Keep the native lifecycle above screens so cold-start notification taps survive hydration. */
export function NotificationProvider({
  children,
}: React.PropsWithChildren): React.JSX.Element {
  const controller = useNotificationController();
  const state = useSyncExternalStore(
    controller?.subscribe ?? (() => () => undefined),
    controller?.getSnapshot ?? (() => empty),
    () => empty,
  );
  useControllerLifecycle(controller);
  const value = useMemo(() => ({ controller, state }), [controller, state]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useNotifications() {
  return useContext(Context);
}

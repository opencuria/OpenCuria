import { useCallback, useEffect, useRef } from "react";
import { errorMessage } from "../errors";
import type { SessionHandles } from "./sessionState";

export type RegisterResource = (dispose: () => void) => () => void;

/**
 * Calls `end` when the provider unmounts for good: a remount right after
 * (React's development double mount) keeps the scope.
 */
function useScopeLifecycle(end: () => void): void {
  const lifecycleRef = useRef(0);
  useEffect(() => {
    lifecycleRef.current += 1;
    return () => {
      const lifecycle = ++lifecycleRef.current;
      queueMicrotask(() => {
        if (lifecycleRef.current === lifecycle) end();
      });
    };
  }, [end]);
}

/**
 * What lives as long as one sign-in: resources disposed with its client,
 * cleanups that must finish before signing out (device revocation) and
 * refreshes that run when the app returns to the foreground. Unmounting
 * the provider disposes the scope.
 */
export function useSessionResources({
  clientRef,
  generationRef,
  setClient,
  setError,
}: SessionHandles) {
  const resourcesRef = useRef(new Set<() => void>());
  const signOutCleanupsRef = useRef(new Set<() => Promise<void>>());
  const foregroundRefreshersRef = useRef(new Set<() => void | Promise<void>>());

  const disposeScope = useCallback(
    (updateClientState = true) => {
      foregroundRefreshersRef.current.clear();
      for (const dispose of resourcesRef.current) {
        try {
          dispose();
        } catch {
          /* Teardown must continue for every resource. */
        }
      }
      resourcesRef.current.clear();
      signOutCleanupsRef.current.clear();
      clientRef.current?.realtime.dispose();
      clientRef.current = null;
      if (updateClientState) setClient(null);
    },
    [clientRef, setClient],
  );

  const registerResource = useCallback<RegisterResource>(
    (dispose) => {
      if (!clientRef.current) {
        dispose();
        return () => undefined;
      }
      resourcesRef.current.add(dispose);
      return () => resourcesRef.current.delete(dispose);
    },
    [clientRef],
  );

  const registerSignOutCleanup = useCallback((cleanup: () => Promise<void>) => {
    signOutCleanupsRef.current.add(cleanup);
    return () => {
      signOutCleanupsRef.current.delete(cleanup);
    };
  }, []);

  /** Runs the sign-out cleanups; false (with an error shown) when one fails. */
  const revokeDevices = useCallback(async (): Promise<boolean> => {
    try {
      for (const cleanup of [...signOutCleanupsRef.current]) await cleanup();
      return true;
    } catch (cause) {
      setError(
        errorMessage(cause, "Could not revoke this device's notifications."),
      );
      return false;
    }
  }, [setError]);

  const registerForegroundRefresh = useCallback(
    (refresh: () => void | Promise<void>) => {
      foregroundRefreshersRef.current.add(refresh);
      return () => foregroundRefreshersRef.current.delete(refresh);
    },
    [],
  );

  useScopeLifecycle(
    useCallback(() => {
      // Work of the ended sign-in stops; the client goes with the provider.
      generationRef.current += 1;
      disposeScope(false);
    }, [disposeScope, generationRef]),
  );

  return {
    disposeScope,
    registerResource,
    registerSignOutCleanup,
    registerForegroundRefresh,
    revokeDevices,
    foregroundRefreshersRef,
  };
}

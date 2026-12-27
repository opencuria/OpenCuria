import type {
  PasswordChangeInput,
  ProfileUpdateInput,
} from "@opencuria/client/types/account";
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import { useSessionActions } from "./sessionActions";
import { useSessionAuth } from "./sessionAuth";
import { useConnectivity } from "./sessionConnectivity";
import {
  useSessionResources,
  type RegisterResource,
  type SignOutCleanup,
} from "./sessionResources";
import { useVersionCheck, type VersionProblem } from "./serverVersion";
import { useSessionState, type SessionState } from "./sessionState";

interface SessionContextValue extends SessionState {
  login: (serverUrl: string, email: string, password: string) => Promise<void>;
  retry: () => Promise<void>;
  /** This app and the server cannot work together. */
  versionProblem: VersionProblem | null;
  /** Asks the server for its version again. */
  checkVersion: () => Promise<void>;
  signOut: () => Promise<void>;
  /** Signs out every device, this one included; throws when the server cannot. */
  signOutEverywhere: () => Promise<void>;
  /** Saves the signed-in user's name; the session shows it at once. */
  updateProfile: (input: ProfileUpdateInput) => Promise<void>;
  /** Changes the password; this device continues with a new session. */
  changePassword: (input: PasswordChangeInput) => Promise<void>;
  selectOrganization: (id: string) => Promise<void>;
  /** Creates an organization and switches to it. */
  createOrganization: (name: string) => Promise<void>;
  registerResource: RegisterResource;
  registerSignOutCleanup: (cleanup: SignOutCleanup) => () => void;
  registerForegroundRefresh: (
    refresh: () => void | Promise<void>,
  ) => () => void;
  clearError: () => void;
}

const SessionContext = createContext<SessionContextValue | null>(null);

/**
 * Owns the sign-in of the process: state and handles (`sessionState`), the
 * per-sign-in resource scope (`sessionResources`), authentication
 * (`sessionAuth`), the session actions (`sessionActions`) and foreground and
 * connectivity handling (`sessionConnectivity`).
 */
function SessionProvider({
  children,
}: React.PropsWithChildren): React.JSX.Element {
  const { state, handles } = useSessionState();
  const resources = useSessionResources(handles);
  const { disposeScope, revokeDevices, restoreDevices } = resources;
  const auth = useSessionAuth(handles, disposeScope);
  const { actions, selectOrganization } = useSessionActions(
    { handles, disposeScope, revokeDevices, restoreDevices, auth },
    state.organizations,
  );

  useConnectivity({
    client: state.client,
    offline: state.offline,
    setOffline: handles.setOffline,
    offlineRef: handles.offlineRef,
    userRef: handles.userRef,
    clientRef: handles.clientRef,
    generationRef: handles.generationRef,
    reconnect: actions.reconnect,
    foregroundRefreshersRef: resources.foregroundRefreshersRef,
  });

  const { versionProblem, checkVersion } = useVersionCheck(
    state.client,
    state.offline,
  );
  const { setError } = handles;
  const clearError = useCallback(() => {
    setError(null);
  }, [setError]);
  const {
    registerResource,
    registerSignOutCleanup,
    registerForegroundRefresh,
  } = resources;
  const value = useMemo<SessionContextValue>(
    () => ({
      ...state,
      login: actions.login,
      retry: actions.retry,
      versionProblem,
      checkVersion,
      signOut: actions.signOut,
      signOutEverywhere: actions.signOutEverywhere,
      updateProfile: actions.updateProfile,
      changePassword: actions.changePassword,
      selectOrganization,
      createOrganization: actions.createOrganization,
      registerResource,
      registerSignOutCleanup,
      registerForegroundRefresh,
      clearError,
    }),
    [
      state,
      actions,
      versionProblem,
      checkVersion,
      selectOrganization,
      registerResource,
      registerSignOutCleanup,
      registerForegroundRefresh,
      clearError,
    ],
  );
  return (
    <SessionContext.Provider value={value}>{children}</SessionContext.Provider>
  );
}

/**
 * The session shared by every React root of the process: OpenCuria's own
 * screen and the companion drawn over an open app (`apps/companion`). One
 * root owns it (sign-in, client, live connection, token refresh); the others
 * relay its value, so there is never a second client refreshing the same
 * tokens. When the owner goes away, a remaining root takes over.
 */
const hub: { owner: symbol | null; value: SessionContextValue | null } = {
  owner: null,
  value: null,
};
const hubListeners = new Set<() => void>();

function notifyHub(): void {
  for (const listener of [...hubListeners]) listener();
}

function subscribeHub(listener: () => void): () => void {
  hubListeners.add(listener);
  return () => hubListeners.delete(listener);
}

/** Publishes the owning root's session to the other roots. */
function HubPublisher({ id }: { id: symbol }): null {
  const value = useContext(SessionContext);
  useLayoutEffect(() => {
    hub.owner ??= id;
    return () => {
      if (hub.owner !== id) return;
      hub.owner = null;
      hub.value = null;
      notifyHub();
    };
  }, [id]);
  useEffect(() => {
    if (hub.owner !== id) return;
    hub.value = value;
    notifyHub();
  }, [id, value]);
  return null;
}

/**
 * The session of a React root: its own `SessionProvider` when no other root
 * owns the session yet, else the owner's value. Every root renders this
 * instead of `SessionProvider`.
 */
export function SessionScope({
  children,
}: React.PropsWithChildren): React.JSX.Element | null {
  const [id] = useState(() => Symbol("session-root"));
  const owner = useSyncExternalStore(
    subscribeHub,
    () => hub.owner,
    () => hub.owner,
  );
  const shared = useSyncExternalStore(
    subscribeHub,
    () => hub.value,
    () => hub.value,
  );
  if (owner === null || owner === id)
    return (
      <SessionProvider>
        <HubPublisher id={id} />
        {children}
      </SessionProvider>
    );
  // The owner publishes its first value right after its first render.
  if (!shared) return null;
  return (
    <SessionContext.Provider value={shared}>{children}</SessionContext.Provider>
  );
}

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession must be used inside SessionScope.");
  return value;
}

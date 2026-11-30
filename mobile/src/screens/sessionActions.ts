import { useCallback, useEffect, useRef } from "react";
import type { Organization } from "@opencuria/client/types/account";
import { isUnreachable } from "../offline/connectivity";
import type { NativeAuthSession } from "../platform/storage";
import { errorMessage } from "../ui/formStates";
import { describeServerUrl, normalizeServerUrl } from "./serverConfig";
import { isUnauthorized, type useSessionAuth } from "./sessionAuth";
import { savedSession, type SessionHandles } from "./sessionState";

/** A slow server does not keep saved chats away for longer than this. */
const OFFLINE_AFTER_MS = 5_000;

/**
 * What the session does: restore the saved sign-in at start (showing saved
 * chats while the server is slow or unreachable), reconnect while offline,
 * sign in, retry, sign out and switch to or create an organization.
 */
export function useSessionActions({
  handles,
  organizations,
  disposeScope,
  revokeDevices,
  auth,
}: {
  handles: SessionHandles;
  organizations: Organization[];
  disposeScope: (updateClientState?: boolean) => void;
  revokeDevices: () => Promise<boolean>;
  auth: ReturnType<typeof useSessionAuth>;
}) {
  const {
    sessionRef,
    clientRef,
    generationRef,
    offlineRef,
    setBooting,
    setSigningIn,
    setUser,
    setOrganizations,
    setError,
    setSessionExpired,
    setReconnecting,
    setCurrentSession,
    setOffline,
  } = handles;
  const {
    saveSession,
    resetSignedOut,
    expireAuthentication,
    makeClient,
    readProfile,
    openOffline,
  } = auth;
  const probeRef = useRef<Promise<void> | null>(null);
  const reconnectRef = useRef<() => Promise<void>>(async () => undefined);

  const authenticateExisting = useCallback(
    async (authSession: NativeAuthSession, generation: number) => {
      setCurrentSession(authSession);
      const instance = makeClient(authSession, generation);
      // Saved chats show while a slow server answers; it takes over then.
      const fallback = setTimeout(() => {
        void openOffline(authSession, generation).then((opened) => {
          if (opened && generation === generationRef.current) setBooting(false);
        });
      }, OFFLINE_AFTER_MS);
      try {
        await readProfile(instance, generation);
        if (generation === generationRef.current) {
          instance.realtime.connect();
          setError(null);
        }
      } catch (cause) {
        if (generation === generationRef.current && !offlineRef.current) {
          // Only the shared client's confirmed rejected-refresh callback expires
          // local auth. Any profile/refresh transport error remains retryable.
          if (
            !isUnreachable(cause) ||
            !(await openOffline(authSession, generation))
          )
            setError(
              errorMessage(cause, "Could not reach this OpenCuria server."),
            );
        }
      } finally {
        clearTimeout(fallback);
        if (generation === generationRef.current) setBooting(false);
      }
    },
    [
      generationRef,
      makeClient,
      offlineRef,
      openOffline,
      readProfile,
      setBooting,
      setCurrentSession,
      setError,
    ],
  );

  /** Offline: check whether the server answers again and go back online. */
  const reconnect = useCallback(async () => {
    const instance = clientRef.current;
    if (!offlineRef.current || !instance) return;
    if (probeRef.current) return probeRef.current;
    const generation = generationRef.current;
    setReconnecting(true);
    const probe = (async () => {
      try {
        await readProfile(instance, generation);
        if (generation === generationRef.current) instance.realtime.connect();
      } catch {
        /* Still offline; the next attempt follows. */
      }
    })();
    probeRef.current = probe;
    try {
      await probe;
    } finally {
      if (probeRef.current === probe) probeRef.current = null;
      setReconnecting(false);
    }
  }, [clientRef, generationRef, offlineRef, readProfile, setReconnecting]);
  reconnectRef.current = reconnect;

  useEffect(() => {
    let alive = true;
    const generation = ++generationRef.current;
    void savedSession
      .load()
      .then(async (saved) => {
        if (!alive || generation !== generationRef.current) return;
        if (!saved) {
          setBooting(false);
          return;
        }
        let normalized: NativeAuthSession;
        try {
          const config = normalizeServerUrl(saved.serverUrl);
          normalized = { ...saved, serverUrl: config.serverUrl };
        } catch {
          if (alive && generation === generationRef.current) {
            setError(
              "The saved server URL is invalid. Sign in with a valid server URL.",
            );
            setBooting(false);
          }
          return;
        }
        await authenticateExisting(normalized, generation);
      })
      .catch((cause: unknown) => {
        if (alive && generation === generationRef.current) {
          setError(errorMessage(cause, "Could not read your secure session."));
          setBooting(false);
        }
      });
    return () => {
      alive = false;
    };
  }, [authenticateExisting, generationRef, setBooting, setError]);

  const login = useCallback(
    async (serverUrl: string, email: string, password: string) => {
      let config: ReturnType<typeof normalizeServerUrl>;
      try {
        config = normalizeServerUrl(serverUrl);
      } catch (cause) {
        setError(errorMessage(cause, "Enter a valid server URL."));
        return;
      }
      const generation = ++generationRef.current;
      disposeScope();
      setSessionExpired(false);
      setUser(null);
      setOrganizations([]);
      setOffline(false);
      setError(null);
      setSessionExpired(false);
      setBooting(true);
      setSigningIn(true);
      const initial: NativeAuthSession = {
        serverUrl: config.serverUrl,
        accessToken: "",
        refreshToken: "",
        organizationId: null,
      };
      setCurrentSession(initial);
      const instance = makeClient(initial, generation);
      setBooting(true);
      try {
        await instance.auth.login(email.trim(), password);
        if (generation !== generationRef.current) return;
        await readProfile(instance, generation);
        if (generation === generationRef.current) {
          instance.realtime.connect();
          setError(null);
        }
      } catch (cause) {
        if (generation === generationRef.current) {
          setError(
            // Without an answer the transport's message (a Java or URL
            // exception) means nothing to the person signing in.
            isUnreachable(cause)
              ? `Can't reach ${describeServerUrl(config.serverUrl)}. Check the address and your connection.`
              : errorMessage(
                  cause,
                  "Sign in failed. Check the server address and your credentials.",
                ),
          );
        }
        // Credentials are cleared only if login itself did not establish a token.
        if (
          generation === generationRef.current &&
          !sessionRef.current?.accessToken
        ) {
          disposeScope();
          setCurrentSession(null);
        }
      } finally {
        if (generation === generationRef.current) setBooting(false);
        setSigningIn(false);
      }
    },
    [
      disposeScope,
      generationRef,
      makeClient,
      readProfile,
      sessionRef,
      setBooting,
      setCurrentSession,
      setError,
      setOffline,
      setOrganizations,
      setSessionExpired,
      setSigningIn,
      setUser,
    ],
  );

  const retry = useCallback(async () => {
    const current = sessionRef.current;
    const activeClient = clientRef.current;
    if (!current) {
      setError(null);
      return;
    }
    if (offlineRef.current) {
      await reconnect();
      return;
    }
    const generation = generationRef.current;
    setBooting(true);
    setError(null);
    try {
      if (!activeClient) {
        await authenticateExisting(current, generation);
        return;
      }
      try {
        await readProfile(activeClient, generation);
      } catch (cause) {
        if (generation === generationRef.current && isUnauthorized(cause)) {
          await expireAuthentication();
          return;
        }
        throw cause;
      }
      if (generation === generationRef.current) {
        activeClient.realtime.connect();
        setError(null);
      }
    } catch (cause) {
      if (
        generation === generationRef.current &&
        !(isUnreachable(cause) && (await openOffline(current, generation)))
      )
        setError(errorMessage(cause, "Could not reach this OpenCuria server."));
    } finally {
      if (generation === generationRef.current) setBooting(false);
    }
  }, [
    authenticateExisting,
    clientRef,
    expireAuthentication,
    generationRef,
    offlineRef,
    openOffline,
    readProfile,
    reconnect,
    sessionRef,
    setBooting,
    setError,
  ]);

  const signOut = useCallback(async () => {
    if (!(await revokeDevices())) return;
    resetSignedOut(null, false);
    try {
      await savedSession.clear();
    } catch (cause) {
      setError(errorMessage(cause, "Could not clear the saved session."));
    }
  }, [resetSignedOut, revokeDevices, setError]);

  /** Switches the session to `id`; the fresh profile must list it. */
  const switchOrganization = useCallback(
    async (id: string) => {
      const current = sessionRef.current;
      if (!current || current.organizationId === id) return;
      if (!(await revokeDevices())) return;
      const generation = ++generationRef.current;
      disposeScope();
      const next = { ...current, organizationId: id };
      setCurrentSession(next);
      setOffline(false);
      setError(null);
      setBooting(true);
      try {
        await saveSession(next, generation);
        if (generation !== generationRef.current) return;
        const instance = makeClient(next, generation);
        await readProfile(instance, generation);
        if (generation === generationRef.current) instance.realtime.connect();
      } catch (cause) {
        if (
          generation === generationRef.current &&
          !(isUnreachable(cause) && (await openOffline(next, generation)))
        )
          setError(errorMessage(cause, "Could not change organization."));
      } finally {
        if (generation === generationRef.current) setBooting(false);
      }
    },
    [
      disposeScope,
      generationRef,
      makeClient,
      openOffline,
      readProfile,
      revokeDevices,
      saveSession,
      sessionRef,
      setBooting,
      setCurrentSession,
      setError,
      setOffline,
    ],
  );

  const selectOrganization = useCallback(
    async (id: string) => {
      if (!organizations.some((organization) => organization.id === id)) return;
      await switchOrganization(id);
    },
    [organizations, switchOrganization],
  );

  const createOrganization = useCallback(
    async (name: string) => {
      const active = clientRef.current;
      if (!active) throw new Error("Sign in to create an organization.");
      const created = await active.organizations.create(name);
      await switchOrganization(created.id);
    },
    [clientRef, switchOrganization],
  );

  return {
    reconnectRef,
    login,
    retry,
    signOut,
    selectOrganization,
    createOrganization,
  };
}

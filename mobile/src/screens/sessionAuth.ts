import { useCallback, useRef } from "react";
import { createClient, type OpenCuriaClient } from "@opencuria/client/client";
import type { AuthUser, TokenPair } from "@opencuria/client/types/account";
import { appScope } from "../apps/appPresentation";
import { offlineStore } from "../offline/offlineStore";
import { clearVoiceClips } from "../voice/voiceClipStore";
import type { NativeAuthSession } from "../platform/storage";
import { errorMessage } from "../ui/formStates";
import { normalizeServerUrl } from "./serverConfig";
import { savedSession, type SessionHandles } from "./sessionState";

/** The account whose data is saved for offline use; null until it is known. */
function savedScope(session: NativeAuthSession): string | null {
  if (session.userId === undefined) return null;
  try {
    return appScope(
      normalizeServerUrl(session.serverUrl).apiBaseUrl,
      session.organizationId,
      session.userId,
    );
  } catch {
    return null;
  }
}

export function isUnauthorized(error: unknown): boolean {
  return Boolean(
    error &&
    typeof error === "object" &&
    "status" in error &&
    (error as { status?: number }).status === 401,
  );
}

/**
 * Authentication of the session: the client bound to one sign-in and its
 * persisted token refreshes, reading the profile (with one token refresh),
 * the profile saved for offline use, and ending a sign-in on this device.
 */
export function useSessionAuth(
  handles: SessionHandles,
  disposeScope: (updateClientState?: boolean) => void,
) {
  const {
    sessionRef,
    clientRef,
    generationRef,
    setBooting,
    setClient,
    setUser,
    setOrganizations,
    setError,
    setSessionExpired,
    setCurrentSession,
    setOffline,
  } = handles;
  /** Counts profiles that came from the server rather than from this device. */
  const freshProfilesRef = useRef(0);
  const saveQueueRef = useRef<Promise<void>>(Promise.resolve());

  /** Store `next` once earlier writes are done, if it is still current. */
  const saveSession = useCallback(
    async (next: NativeAuthSession, generation: number) => {
      const write = saveQueueRef.current.then(async () => {
        if (generation === generationRef.current && sessionRef.current === next)
          await savedSession.save(next);
      });
      saveQueueRef.current = write.catch(() => undefined);
      await write;
    },
    [generationRef, sessionRef],
  );

  /**
   * Leave the signed-in state and drop what was saved for offline use; the
   * stored tokens are cleared by the caller. Returns the new generation.
   */
  const resetSignedOut = useCallback(
    (error: string | null, expired: boolean): number => {
      const generation = ++generationRef.current;
      disposeScope();
      setCurrentSession(null);
      setUser(null);
      setOrganizations([]);
      setOffline(false);
      setError(error);
      setSessionExpired(expired);
      setBooting(false);
      // Saved chats and waiting recordings need a valid sign-in, like the
      // server's: they leave the device with it.
      void offlineStore()
        .clear()
        .catch(() => undefined);
      clearVoiceClips();
      return generation;
    },
    [
      disposeScope,
      generationRef,
      setBooting,
      setCurrentSession,
      setError,
      setOffline,
      setOrganizations,
      setSessionExpired,
      setUser,
    ],
  );

  const expireAuthentication = useCallback(async () => {
    const generation = resetSignedOut(
      "Your session expired. Sign in again.",
      true,
    );
    try {
      await savedSession.clear();
    } catch (cause) {
      if (generation === generationRef.current)
        setError(errorMessage(cause, "Could not clear the saved session."));
    }
  }, [generationRef, resetSignedOut, setError]);

  const makeClient = useCallback(
    (authSession: NativeAuthSession, generation: number): OpenCuriaClient => {
      const config = normalizeServerUrl(authSession.serverUrl);
      /** The session while this sign-in is current, else null. */
      const current = () => {
        const session = sessionRef.current;
        return generation === generationRef.current &&
          session?.serverUrl === authSession.serverUrl
          ? session
          : null;
      };
      const instance = createClient({
        apiBaseUrl: config.apiBaseUrl,
        wsBaseUrl: config.wsBaseUrl,
        getAccessToken: () => {
          const session = current();
          return session ? session.accessToken : null;
        },
        getRefreshToken: () => {
          const session = current();
          return session ? session.refreshToken : null;
        },
        getOrganizationId: () => {
          const session = current();
          return session ? session.organizationId : null;
        },
        setTokens: async (tokens: TokenPair) => {
          const session = current();
          if (!session) return;
          const updated = {
            ...session,
            accessToken: tokens.access_token,
            refreshToken: tokens.refresh_token,
          };
          setCurrentSession(updated);
          await saveSession(updated, generation);
        },
        onAuthenticationExpired: () => {
          if (generation === generationRef.current) {
            void expireAuthentication();
          }
        },
      });
      clientRef.current = instance;
      setClient(instance);
      return instance;
    },
    [
      clientRef,
      expireAuthentication,
      generationRef,
      saveSession,
      sessionRef,
      setClient,
      setCurrentSession,
    ],
  );

  const readProfile = useCallback(
    async (instance: OpenCuriaClient, generation: number) => {
      let profile: AuthUser;
      try {
        profile = await instance.auth.me();
      } catch (firstError) {
        if (!isUnauthorized(firstError)) throw firstError;
        const refreshed = await instance.api.refreshAccessToken();
        if (generation !== generationRef.current) return;
        if (!refreshed) {
          // A false result may mean the refresh endpoint is temporarily offline.
          // Only the client's confirmed 401/403 callback may expire local auth.
          throw new Error(
            "Could not verify your saved session. Check the connection and retry.",
          );
        }
        try {
          profile = await instance.auth.me();
        } catch (retryError) {
          if (isUnauthorized(retryError)) {
            // The server answered: this is no reason to work offline.
            throw Object.assign(
              new Error(
                "Could not verify your saved session. Check the connection and retry.",
              ),
              { status: 401 },
            );
          }
          throw retryError;
        }
      }
      if (generation !== generationRef.current) return;
      const orgs = Array.isArray(profile.organizations)
        ? profile.organizations
        : [];
      const current = sessionRef.current;
      if (!current) return;
      const selected =
        orgs.length === 0
          ? null
          : orgs.some((org) => org.id === current.organizationId)
            ? current.organizationId
            : (orgs[0]?.id ?? null);
      const next = { ...current, organizationId: selected, userId: profile.id };
      setCurrentSession(next);
      freshProfilesRef.current += 1;
      setUser(profile);
      setOrganizations(orgs);
      setOffline(false);
      const scope = savedScope(next);
      if (scope)
        void offlineStore()
          .account(scope)
          .saveProfile(profile, orgs)
          .catch(() => undefined);
      if (next !== current) await saveSession(next, generation);
    },
    [
      generationRef,
      saveSession,
      sessionRef,
      setCurrentSession,
      setOffline,
      setOrganizations,
      setUser,
    ],
  );

  /**
   * Show what this device saved for the session's account while the server
   * cannot be reached. False when nothing is saved (or the server answered
   * meanwhile); the caller then reports the failure.
   */
  const openOffline = useCallback(
    async (authSession: NativeAuthSession, generation: number) => {
      const scope = savedScope(sessionRef.current ?? authSession);
      if (!scope) return false;
      const fresh = freshProfilesRef.current;
      const saved = await offlineStore()
        .account(scope)
        .loadProfile()
        .catch(() => null);
      if (
        !saved ||
        generation !== generationRef.current ||
        freshProfilesRef.current !== fresh
      )
        return false;
      setUser(saved.user);
      setOrganizations(saved.organizations);
      setError(null);
      setOffline(true);
      return true;
    },
    [
      generationRef,
      sessionRef,
      setError,
      setOffline,
      setOrganizations,
      setUser,
    ],
  );

  return {
    saveSession,
    resetSignedOut,
    expireAuthentication,
    makeClient,
    readProfile,
    openOffline,
  };
}

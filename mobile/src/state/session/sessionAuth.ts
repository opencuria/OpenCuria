import { useState } from "react";
import { createClient, type OpenCuriaClient } from "@opencuria/client/client";
import type {
  AuthUser,
  Organization,
  TokenPair,
} from "@opencuria/client/types/account";
import { appScope } from "./accountScope";
import { offlineStore } from "../../offline/offlineStore";
import { clearVoiceClips } from "../../voice/voiceClipStore";
import { forgetAccounts } from "../../notifications/forgetAccounts";
import { SerialQueue } from "../../platform/serialQueue";
import type { NativeAuthSession } from "../../platform/storage";
import { errorMessage } from "@opencuria/client/failures";
import { normalizeServerUrl } from "./serverConfig";
import { savedSession, type SessionHandles } from "./sessionState";

const UNVERIFIED_SESSION =
  "Could not verify your saved session. Check the connection and retry.";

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
  return (
    typeof error === "object" &&
    error !== null &&
    Reflect.get(error, "status") === 401
  );
}

/** The organization a profile opens with: the saved one if it still has it. */
function selectedOrganization(
  organizations: Organization[],
  saved: string | null,
): string | null {
  if (organizations.some((org) => org.id === saved)) return saved;
  return organizations[0]?.id ?? null;
}

/**
 * Authentication of the session: the client bound to one sign-in and its
 * persisted token refreshes, reading the profile (with one token refresh),
 * the profile saved for offline use, and ending a sign-in on this device.
 * One instance serves the provider's whole life; it holds only stable
 * handles.
 */
export class SessionAuth {
  /** Counts profiles that came from the server rather than from this device. */
  private freshProfiles = 0;
  private readonly saves = new SerialQueue();

  constructor(
    private readonly handles: SessionHandles,
    private readonly disposeScope: (updateClientState?: boolean) => void,
  ) {}

  /** Store `next` once earlier writes are done, if it is still current. */
  readonly saveSession = (
    next: NativeAuthSession,
    generation: number,
  ): Promise<void> =>
    this.saves.run(async () => {
      const { generationRef, sessionRef } = this.handles;
      if (generation === generationRef.current && sessionRef.current === next)
        await savedSession.save(next);
    });

  /**
   * Leave the signed-in state and drop what was saved for offline use; the
   * stored tokens are cleared by the caller. Returns the new generation.
   */
  readonly resetSignedOut = (
    error: string | null,
    expired: boolean,
  ): number => {
    const handles = this.handles;
    const generation = ++handles.generationRef.current;
    this.disposeScope();
    handles.setCurrentSession(null);
    handles.setUser(null);
    handles.setOrganizations([]);
    handles.setOffline(false);
    handles.setError(error);
    handles.setSessionExpired(expired);
    handles.setBooting(false);
    // Saved chats, waiting recordings and what the lock screen shows need a
    // valid sign-in, like the server's: they leave the device with it.
    void offlineStore()
      .clear()
      .catch(() => undefined);
    clearVoiceClips();
    void forgetAccounts().catch(() => undefined);
    return generation;
  };

  readonly expireAuthentication = async (): Promise<void> => {
    const generation = this.resetSignedOut(
      "Your session expired. Sign in again.",
      true,
    );
    try {
      await savedSession.clear();
    } catch (cause) {
      if (generation === this.handles.generationRef.current)
        this.handles.setError(
          errorMessage(cause, "Could not clear the saved session."),
        );
    }
  };

  readonly makeClient = (
    authSession: NativeAuthSession,
    generation: number,
  ): OpenCuriaClient => {
    const config = normalizeServerUrl(authSession.serverUrl);
    const { generationRef, sessionRef } = this.handles;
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
      getAccessToken: () => current()?.accessToken ?? null,
      getRefreshToken: () => current()?.refreshToken ?? null,
      getOrganizationId: () => current()?.organizationId ?? null,
      setTokens: (tokens: TokenPair) =>
        this.storeTokens(tokens, current(), generation),
      onAuthenticationExpired: () => {
        if (generation === generationRef.current)
          void this.expireAuthentication();
      },
    });
    this.handles.clientRef.current = instance;
    this.handles.setClient(instance);
    return instance;
  };

  /** Keep `tokens` for `session` (none: its sign-in ended) and save them. */
  private async storeTokens(
    tokens: TokenPair,
    session: NativeAuthSession | null,
    generation: number,
  ): Promise<void> {
    if (!session) return;
    const updated = {
      ...session,
      accessToken: tokens.access_token,
      refreshToken: tokens.refresh_token,
    };
    this.handles.setCurrentSession(updated);
    await this.saveSession(updated, generation);
  }

  /**
   * Take over the tokens of a new session the server opened for this
   * device (after a password change), as a login does: kept and saved for
   * the current sign-in, then the client and its connection use them.
   */
  readonly replaceTokens = async (
    instance: OpenCuriaClient,
    tokens: TokenPair,
    generation: number,
  ): Promise<void> => {
    const { generationRef, sessionRef } = this.handles;
    if (generation !== generationRef.current) return;
    await this.storeTokens(tokens, sessionRef.current, generation);
    instance.api.notifyTokensChanged();
  };

  readonly readProfile = async (
    instance: OpenCuriaClient,
    generation: number,
  ): Promise<void> => {
    const profile = await this.fetchProfile(instance, generation);
    if (profile) await this.applyProfile(profile, generation);
  };

  /** The profile, after one token refresh when the access token expired. */
  private async fetchProfile(
    instance: OpenCuriaClient,
    generation: number,
  ): Promise<AuthUser | null> {
    try {
      return await instance.auth.me();
    } catch (firstError) {
      if (!isUnauthorized(firstError)) throw firstError;
    }
    const refreshed = await instance.api.refreshAccessToken();
    if (generation !== this.handles.generationRef.current) return null;
    // A false result may mean the refresh endpoint is temporarily offline.
    // Only the client's confirmed 401/403 callback may expire local auth.
    if (!refreshed) throw new Error(UNVERIFIED_SESSION);
    try {
      return await instance.auth.me();
    } catch (retryError) {
      // The server answered: this is no reason to work offline.
      if (isUnauthorized(retryError))
        throw Object.assign(new Error(UNVERIFIED_SESSION), { status: 401 });
      throw retryError;
    }
  }

  /**
   * Take a profile from the server over (read or just saved) and save it
   * for offline use, unless its sign-in ended meanwhile.
   */
  readonly applyProfile = async (
    profile: AuthUser,
    generation: number,
  ): Promise<void> => {
    const handles = this.handles;
    const orgs = Array.isArray(profile.organizations)
      ? profile.organizations
      : [];
    const current = handles.sessionRef.current;
    if (!current || generation !== handles.generationRef.current) return;
    const next = {
      ...current,
      organizationId: selectedOrganization(orgs, current.organizationId),
      userId: profile.id,
    };
    handles.setCurrentSession(next);
    this.freshProfiles += 1;
    handles.setUser(profile);
    handles.setOrganizations(orgs);
    handles.setOffline(false);
    const scope = savedScope(next);
    if (scope)
      void offlineStore()
        .account(scope)
        .saveProfile(profile, orgs)
        .catch(() => undefined);
    await this.saveSession(next, generation);
  };

  /**
   * Show what this device saved for the session's account while the server
   * cannot be reached. False when nothing is saved (or the server answered
   * meanwhile); the caller then reports the failure.
   */
  readonly openOffline = async (
    authSession: NativeAuthSession,
    generation: number,
  ): Promise<boolean> => {
    const handles = this.handles;
    const scope = savedScope(handles.sessionRef.current ?? authSession);
    if (!scope) return false;
    const fresh = this.freshProfiles;
    const saved = await offlineStore()
      .account(scope)
      .loadProfile()
      .catch(() => null);
    if (
      !saved ||
      generation !== handles.generationRef.current ||
      this.freshProfiles !== fresh
    )
      return false;
    handles.setUser(saved.user);
    handles.setOrganizations(saved.organizations);
    handles.setError(null);
    handles.setOffline(true);
    return true;
  };
}

/** The session's authentication, one instance for the provider's life. */
export function useSessionAuth(
  handles: SessionHandles,
  disposeScope: (updateClientState?: boolean) => void,
): SessionAuth {
  const [auth] = useState(() => new SessionAuth(handles, disposeScope));
  return auth;
}

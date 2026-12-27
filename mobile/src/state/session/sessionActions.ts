import { useCallback, useEffect, useState } from "react";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  Organization,
  PasswordChangeInput,
  ProfileUpdateInput,
} from "@opencuria/client/types/account";
import { isUnreachable } from "../../offline/connectivity";
import { readWhenUnlocked } from "../../platform/keychainLock";
import type { NativeAuthSession } from "../../platform/storage";
import { errorMessage } from "@opencuria/client/failures";
import { describeServerUrl, normalizeServerUrl } from "./serverConfig";
import { serverVersion, versionProblem } from "./serverVersion";
import { isUnauthorized, type SessionAuth } from "./sessionAuth";
import { savedSession, type SessionHandles } from "./sessionState";

/** A slow server does not keep saved chats away for longer than this. */
const OFFLINE_AFTER_MS = 5_000;
/** Signing out waits this long at most for the server to end the session. */
const LOGOUT_TIMEOUT_MS = 3_000;
const UNREACHABLE = "Could not reach this OpenCuria server.";

/** What the session actions work with; every part is stable. */
export interface SessionActionParts {
  handles: SessionHandles;
  disposeScope: (updateClientState?: boolean) => void;
  revokeDevices: () => Promise<boolean>;
  restoreDevices: () => void;
  auth: SessionAuth;
}

/** The message for a failed sign-in. */
async function loginFailure(
  cause: unknown,
  serverUrl: string,
  instance: OpenCuriaClient,
): Promise<string> {
  if (!isUnreachable(cause)) {
    // The two not working together explains more than the refusal.
    const problem = await serverVersion(instance.instance).then(
      versionProblem,
      () => null,
    );
    if (problem) return `${problem.title}. ${problem.message}`;
  }
  // Without an answer the transport's message (a Java or URL exception)
  // means nothing to the person signing in.
  return isUnreachable(cause)
    ? `Can't reach ${describeServerUrl(serverUrl)}. Check the address and your connection.`
    : errorMessage(
        cause,
        "Sign in failed. Check the server address and your credentials.",
      );
}

/**
 * What the session does: restore the saved sign-in at start (showing saved
 * chats while the server is slow or unreachable), reconnect while offline,
 * sign in, retry, sign out and switch to or create an organization. One
 * instance serves the provider's whole life.
 */
class SessionActions {
  private probe: Promise<void> | null = null;

  constructor(private readonly parts: SessionActionParts) {}

  private get handles(): SessionHandles {
    return this.parts.handles;
  }

  private isCurrent(generation: number): boolean {
    return generation === this.handles.generationRef.current;
  }

  /** Report `cause` unless saved data can show instead (unreachable server). */
  private async reportUnlessOffline(
    cause: unknown,
    session: NativeAuthSession,
    generation: number,
    fallback: string,
  ): Promise<void> {
    if (!this.isCurrent(generation)) return;
    if (
      isUnreachable(cause) &&
      (await this.parts.auth.openOffline(session, generation))
    )
      return;
    this.handles.setError(errorMessage(cause, fallback));
  }

  /** Read the profile with `instance` and go live while still current. */
  private async goLive(
    instance: OpenCuriaClient,
    generation: number,
  ): Promise<void> {
    await this.parts.auth.readProfile(instance, generation);
    if (!this.isCurrent(generation)) return;
    instance.realtime.connect();
    this.handles.setError(null);
  }

  private async authenticateExisting(
    authSession: NativeAuthSession,
    generation: number,
  ): Promise<void> {
    const { auth } = this.parts;
    this.handles.setCurrentSession(authSession);
    const instance = auth.makeClient(authSession, generation);
    // Saved chats show while a slow server answers; it takes over then.
    const fallback = setTimeout(() => {
      void auth.openOffline(authSession, generation).then((opened) => {
        if (opened && this.isCurrent(generation))
          this.handles.setBooting(false);
      });
    }, OFFLINE_AFTER_MS);
    try {
      await this.goLive(instance, generation);
    } catch (cause) {
      // Only the shared client's confirmed rejected-refresh callback expires
      // local auth. Any profile/refresh transport error remains retryable.
      if (!this.handles.offlineRef.current)
        await this.reportUnlessOffline(
          cause,
          authSession,
          generation,
          UNREACHABLE,
        );
    } finally {
      clearTimeout(fallback);
      if (this.isCurrent(generation)) this.handles.setBooting(false);
    }
  }

  /** Offline: check whether the server answers again and go back online. */
  readonly reconnect = async (): Promise<void> => {
    const instance = this.handles.clientRef.current;
    if (!this.handles.offlineRef.current || !instance) return;
    if (this.probe) return this.probe;
    const generation = this.handles.generationRef.current;
    this.handles.setReconnecting(true);
    const probe = (async () => {
      try {
        await this.parts.auth.readProfile(instance, generation);
        if (this.isCurrent(generation)) instance.realtime.connect();
      } catch {
        /* Still offline; the next attempt follows. */
      }
    })();
    this.probe = probe;
    try {
      await probe;
    } finally {
      if (this.probe === probe) this.probe = null;
      this.handles.setReconnecting(false);
    }
  };

  /**
   * Restore the sign-in saved on this device; the returned function stops
   * it from applying (the provider unmounted).
   */
  readonly restore = (): (() => void) => {
    let alive = true;
    const stop = new AbortController();
    const generation = ++this.handles.generationRef.current;
    const live = () => alive && this.isCurrent(generation);
    // Started in the background on a locked phone, the app waits for the
    // keychain instead of showing the sign-in as if there were none.
    void readWhenUnlocked(() => savedSession.load(), stop.signal)
      .then(async (saved) => {
        if (!live()) return;
        const session = saved && this.withNormalizedServer(saved, live);
        if (session) await this.authenticateExisting(session, generation);
        else if (saved === null) this.handles.setBooting(false);
      })
      .catch((cause: unknown) => {
        if (!live()) return;
        this.handles.setError(
          errorMessage(cause, "Could not read your secure session."),
        );
        this.handles.setBooting(false);
      });
    return () => {
      alive = false;
      stop.abort();
    };
  };

  /** The saved session with its server URL normalized; null when invalid. */
  private withNormalizedServer(
    saved: NativeAuthSession,
    live: () => boolean,
  ): NativeAuthSession | null {
    try {
      return {
        ...saved,
        serverUrl: normalizeServerUrl(saved.serverUrl).serverUrl,
      };
    } catch {
      if (live()) {
        this.handles.setError(
          "The saved server URL is invalid. Sign in with a valid server URL.",
        );
        this.handles.setBooting(false);
      }
      return null;
    }
  }

  readonly login = async (
    serverUrl: string,
    email: string,
    password: string,
  ): Promise<void> => {
    let config: ReturnType<typeof normalizeServerUrl>;
    try {
      config = normalizeServerUrl(serverUrl);
    } catch (cause) {
      this.handles.setError(errorMessage(cause, "Enter a valid server URL."));
      return;
    }
    const generation = this.startSignIn();
    const initial: NativeAuthSession = {
      serverUrl: config.serverUrl,
      accessToken: "",
      refreshToken: "",
      organizationId: null,
    };
    this.handles.setCurrentSession(initial);
    const instance = this.parts.auth.makeClient(initial, generation);
    try {
      await instance.auth.login(email.trim(), password);
      if (this.isCurrent(generation)) await this.goLive(instance, generation);
    } catch (cause) {
      const failure = await loginFailure(cause, config.serverUrl, instance);
      if (this.isCurrent(generation)) {
        this.handles.setError(failure);
        // Credentials are cleared only if login itself did not establish a token.
        if (!this.handles.sessionRef.current?.accessToken) {
          this.parts.disposeScope();
          this.handles.setCurrentSession(null);
        }
      }
    } finally {
      if (this.isCurrent(generation)) this.handles.setBooting(false);
      this.handles.setSigningIn(false);
    }
  };

  /** Forget the previous sign-in's state; returns the new generation. */
  private startSignIn(): number {
    const handles = this.handles;
    const generation = ++handles.generationRef.current;
    this.parts.disposeScope();
    handles.setSessionExpired(false);
    handles.setUser(null);
    handles.setOrganizations([]);
    handles.setOffline(false);
    handles.setError(null);
    handles.setBooting(true);
    handles.setSigningIn(true);
    return generation;
  }

  readonly retry = async (): Promise<void> => {
    const current = this.handles.sessionRef.current;
    if (!current) {
      this.handles.setError(null);
      return;
    }
    if (this.handles.offlineRef.current) {
      await this.reconnect();
      return;
    }
    const activeClient = this.handles.clientRef.current;
    const generation = this.handles.generationRef.current;
    this.handles.setBooting(true);
    this.handles.setError(null);
    try {
      if (activeClient) await this.reverify(activeClient, generation);
      else await this.authenticateExisting(current, generation);
    } catch (cause) {
      await this.reportUnlessOffline(cause, current, generation, UNREACHABLE);
    } finally {
      if (this.isCurrent(generation)) this.handles.setBooting(false);
    }
  };

  /** Read the profile again; a rejected sign-in ends on this device. */
  private async reverify(
    instance: OpenCuriaClient,
    generation: number,
  ): Promise<void> {
    try {
      await this.goLive(instance, generation);
    } catch (cause) {
      if (!this.isCurrent(generation) || !isUnauthorized(cause)) throw cause;
      await this.parts.auth.expireAuthentication();
    }
  }

  /**
   * Revoke this device's notifications (that needs its session), end the
   * session on the server if it answers soon, then forget it here.
   */
  readonly signOut = async (): Promise<void> => {
    if (!(await this.parts.revokeDevices())) return;
    await this.endServerSession();
    await this.forgetSession();
  };

  /**
   * Sign out every device, this one included. When the server cannot end
   * the sessions, the error is thrown and this device stays signed in.
   */
  readonly signOutEverywhere = async (): Promise<void> => {
    const { instance } = this.live("Sign in to sign out everywhere.");
    if (!(await this.parts.revokeDevices())) return;
    try {
      await instance.account.endAllSessions();
    } catch (cause) {
      this.parts.restoreDevices();
      throw cause;
    }
    await this.forgetSession();
  };

  /** Best effort: offline or refused, the tokens leave this device anyway. */
  private async endServerSession(): Promise<void> {
    const instance = this.handles.clientRef.current;
    if (!instance) return;
    const deadline = new AbortController();
    const timer = setTimeout(() => {
      deadline.abort();
    }, LOGOUT_TIMEOUT_MS);
    try {
      await instance.account.logout(deadline.signal);
    } catch {
      /* The session ends on the server when its tokens expire. */
    } finally {
      clearTimeout(timer);
    }
  }

  private async forgetSession(): Promise<void> {
    this.parts.auth.resetSignedOut(null, false);
    try {
      await savedSession.clear();
    } catch (cause) {
      this.handles.setError(
        errorMessage(cause, "Could not clear the saved session."),
      );
    }
  }

  /** The live client and its sign-in; signed out, `message` is thrown. */
  private live(message: string): {
    instance: OpenCuriaClient;
    generation: number;
  } {
    const instance = this.handles.clientRef.current;
    if (!instance) throw new Error(message);
    return { instance, generation: this.handles.generationRef.current };
  }

  /** Renames the signed-in user; the session shows the saved name at once. */
  readonly updateProfile = async (input: ProfileUpdateInput): Promise<void> => {
    const { instance, generation } = this.live("Sign in to change your name.");
    const profile = await instance.account.updateProfile(input);
    await this.parts.auth.applyProfile(profile, generation);
  };

  /**
   * Changes the password. The server ends every session, this device's
   * too, and answers with the tokens of a new one for this device.
   */
  readonly changePassword = async (
    input: PasswordChangeInput,
  ): Promise<void> => {
    const { instance, generation } = this.live(
      "Sign in to change your password.",
    );
    const tokens = await instance.account.changePassword(input);
    await this.parts.auth.replaceTokens(instance, tokens, generation);
  };

  /** Switches the session to `id`; the fresh profile must list it. */
  readonly switchOrganization = async (id: string): Promise<void> => {
    const current = this.handles.sessionRef.current;
    if (!current || current.organizationId === id) return;
    if (!(await this.parts.revokeDevices())) return;
    const generation = ++this.handles.generationRef.current;
    this.parts.disposeScope();
    const next = { ...current, organizationId: id };
    this.handles.setCurrentSession(next);
    this.handles.setOffline(false);
    this.handles.setError(null);
    this.handles.setBooting(true);
    try {
      await this.parts.auth.saveSession(next, generation);
      if (!this.isCurrent(generation)) return;
      const instance = this.parts.auth.makeClient(next, generation);
      await this.parts.auth.readProfile(instance, generation);
      if (this.isCurrent(generation)) instance.realtime.connect();
    } catch (cause) {
      await this.reportUnlessOffline(
        cause,
        next,
        generation,
        "Could not change organization.",
      );
    } finally {
      if (this.isCurrent(generation)) this.handles.setBooting(false);
    }
  };

  readonly createOrganization = async (name: string): Promise<void> => {
    const { instance } = this.live("Sign in to create an organization.");
    const created = await instance.organizations.create(name);
    await this.switchOrganization(created.id);
  };
}

/**
 * The session actions for the provider's life; restoring the saved sign-in
 * starts on mount. Selecting an organization accepts only listed ones.
 */
export function useSessionActions(
  parts: SessionActionParts,
  organizations: Organization[],
) {
  const [actions] = useState(() => new SessionActions(parts));
  useEffect(() => actions.restore(), [actions]);
  const selectOrganization = useCallback(
    async (id: string) => {
      if (!organizations.some((organization) => organization.id === id)) return;
      await actions.switchOrganization(id);
    },
    [actions, organizations],
  );
  return { actions, selectOrganization };
}

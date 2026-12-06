import {
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { AuthUser, Organization } from "@opencuria/client/types/account";
import {
  NativeSessionStorage,
  type NativeAuthSession,
} from "../../platform/storage";

/** The sign-in kept on this device (server, tokens, organization). */
export const savedSession = new NativeSessionStorage();

/** What the session provider renders and publishes. */
export interface SessionState {
  booting: boolean;
  /** A sign-in from the login screen runs; the form stays up meanwhile. */
  signingIn: boolean;
  session: NativeAuthSession | null;
  client: OpenCuriaClient | null;
  user: AuthUser | null;
  organizations: Organization[];
  error: string | null;
  sessionExpired: boolean;
  /**
   * The server cannot be reached: the profile, chats and lists saved on this
   * device show instead, and OpenCuria reconnects by itself.
   */
  offline: boolean;
  /** A reconnect attempt is running while offline. */
  reconnecting: boolean;
}

/**
 * Refs and setters of the session provider. They are the same objects for
 * the provider's whole life, so callbacks built on them stay stable.
 */
export interface SessionHandles {
  /** The current session, ahead of the next render. */
  sessionRef: RefObject<NativeAuthSession | null>;
  clientRef: RefObject<OpenCuriaClient | null>;
  /** Each sign-in, sign-out and switch starts a generation; older work stops. */
  generationRef: RefObject<number>;
  offlineRef: RefObject<boolean>;
  userRef: RefObject<AuthUser | null>;
  setBooting: Dispatch<SetStateAction<boolean>>;
  setSigningIn: Dispatch<SetStateAction<boolean>>;
  setClient: Dispatch<SetStateAction<OpenCuriaClient | null>>;
  setUser: Dispatch<SetStateAction<AuthUser | null>>;
  setOrganizations: Dispatch<SetStateAction<Organization[]>>;
  setError: Dispatch<SetStateAction<string | null>>;
  setSessionExpired: Dispatch<SetStateAction<boolean>>;
  setReconnecting: Dispatch<SetStateAction<boolean>>;
  setCurrentSession: (next: NativeAuthSession | null) => void;
  setOffline: (value: boolean) => void;
}

/** State of the session provider and the stable handles its hooks share. */
export function useSessionState(): {
  state: SessionState;
  handles: SessionHandles;
} {
  const [booting, setBooting] = useState(true);
  const [signingIn, setSigningIn] = useState(false);
  const [session, setSession] = useState<NativeAuthSession | null>(null);
  const [client, setClient] = useState<OpenCuriaClient | null>(null);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [organizations, setOrganizations] = useState<Organization[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [offline, setOfflineState] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const offlineRef = useRef(false);
  const userRef = useRef<AuthUser | null>(null);
  useLayoutEffect(() => {
    userRef.current = user;
  }, [user]);
  const sessionRef = useRef<NativeAuthSession | null>(null);
  const clientRef = useRef<OpenCuriaClient | null>(null);
  const generationRef = useRef(0);

  const [handles] = useState<SessionHandles>(() => ({
    sessionRef,
    clientRef,
    generationRef,
    offlineRef,
    userRef,
    setBooting,
    setSigningIn,
    setClient,
    setUser,
    setOrganizations,
    setError,
    setSessionExpired,
    setReconnecting,
    setCurrentSession: (next) => {
      sessionRef.current = next;
      setSession(next);
    },
    setOffline: (value) => {
      offlineRef.current = value;
      setOfflineState(value);
    },
  }));

  const state = useMemo<SessionState>(
    () => ({
      booting,
      signingIn,
      session,
      client,
      user,
      organizations,
      error,
      sessionExpired,
      offline,
      reconnecting,
    }),
    [
      booting,
      signingIn,
      session,
      client,
      user,
      organizations,
      error,
      sessionExpired,
      offline,
      reconnecting,
    ],
  );
  return { state, handles };
}

/** Session handles over plain values, shared by the session hook tests. */
import type { SetStateAction } from "react";
import type {
  CreateClientOptions,
  OpenCuriaClient,
} from "@opencuria/client/client";
import type { AuthUser, Organization } from "@opencuria/client/types/account";
import type { NativeAuthSession } from "../../platform/storage";
import type { SessionHandles } from "./sessionState";

/** What the setters of {@link sessionHandles} last wrote. */
export interface HandleValues {
  booting: boolean;
  signingIn: boolean;
  session: NativeAuthSession | null;
  client: OpenCuriaClient | null;
  user: AuthUser | null;
  organizations: Organization[];
  error: string | null;
  sessionExpired: boolean;
  offline: boolean;
  reconnecting: boolean;
}

function apply<T>(current: T, next: SetStateAction<T>): T {
  return typeof next === "function"
    ? (next as (previous: T) => T)(current)
    : next;
}

/** Handles whose setters write into `values` and keep the refs in step. */
export function sessionHandles(): SessionHandles & { values: HandleValues } {
  const values: HandleValues = {
    booting: true,
    signingIn: false,
    session: null,
    client: null,
    user: null,
    organizations: [],
    error: null,
    sessionExpired: false,
    offline: false,
    reconnecting: false,
  };
  const setter =
    <K extends keyof HandleValues>(key: K) =>
    (next: SetStateAction<HandleValues[K]>) => {
      values[key] = apply(values[key], next);
    };
  const handles: SessionHandles & { values: HandleValues } = {
    values,
    sessionRef: { current: null },
    clientRef: { current: null },
    generationRef: { current: 0 },
    offlineRef: { current: false },
    userRef: { current: null },
    setBooting: setter("booting"),
    setSigningIn: setter("signingIn"),
    setClient: setter("client"),
    setUser: (next) => {
      values.user = apply(values.user, next);
      handles.userRef.current = values.user;
    },
    setOrganizations: setter("organizations"),
    setError: setter("error"),
    setSessionExpired: setter("sessionExpired"),
    setReconnecting: setter("reconnecting"),
    setCurrentSession: (next) => {
      handles.sessionRef.current = next;
      values.session = next;
    },
    setOffline: (value) => {
      handles.offlineRef.current = value;
      values.offline = value;
    },
  };
  return handles;
}

/** A signed-in session on `https://curia.example`. */
export function signedIn(
  overrides: Partial<NativeAuthSession> = {},
): NativeAuthSession {
  return {
    serverUrl: "https://curia.example",
    accessToken: "access",
    refreshToken: "refresh",
    organizationId: "org-a",
    userId: 7,
    ...overrides,
  };
}

export const orgA: Organization = {
  id: "org-a",
  name: "A",
  slug: "a",
  role: "owner",
  created_at: "",
};
export const orgB: Organization = {
  ...orgA,
  id: "org-b",
  name: "B",
  slug: "b",
};

/** The profile of the signed-in account, a member of both organizations. */
export const profile: AuthUser = {
  id: 7,
  email: "ada@example.com",
  first_name: "Ada",
  last_name: "",
  is_instance_admin: false,
  has_password: true,
  organizations: [orgA, orgB],
};

/**
 * Module stand-ins for `jest.mock(name, () => jest.requireActual<Fixtures>(path).x())`:
 * an empty secure store and a client module whose `createClient` the test sets.
 */
export function secureStoreModule() {
  return {
    getItemAsync: jest.fn(() => Promise.resolve(null)),
    setItemAsync: jest.fn(() => Promise.resolve()),
    deleteItemAsync: jest.fn(() => Promise.resolve()),
  };
}

export function clientModule() {
  return { createClient: jest.fn() };
}

/** The real `createClient`, for client doubles of tests that mock it. */
export function realCreateClient(
  options: CreateClientOptions,
): OpenCuriaClient {
  return jest
    .requireActual<
      typeof import("@opencuria/client/client")
    >("@opencuria/client/client")
    .createClient(options);
}

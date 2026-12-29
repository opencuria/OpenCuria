/** A complete useSession() value for screen tests that mock the session (Jest). */
import type { useSession } from "./SessionContext";

type SessionValue = ReturnType<typeof useSession>;

/** A signed-out, settled session; `overrides` set what a test checks. */
export function buildSessionValue(
  overrides: Partial<SessionValue> = {},
): SessionValue {
  return {
    booting: false,
    signingIn: false,
    session: null,
    client: null,
    user: null,
    organizations: [],
    error: null,
    sessionExpired: false,
    offline: false,
    reconnecting: false,
    login: jest.fn(),
    retry: jest.fn(),
    versionProblem: null,
    checkVersion: jest.fn(),
    signOut: jest.fn(),
    signOutEverywhere: jest.fn(),
    updateProfile: jest.fn(),
    changePassword: jest.fn(),
    selectOrganization: jest.fn(),
    clearError: jest.fn(),
    registerResource: jest.fn(() => jest.fn()),
    registerForegroundRefresh: jest.fn(() => jest.fn()),
    registerSignOutCleanup: jest.fn(() => jest.fn()),
    createOrganization: jest.fn(),
    ...overrides,
  };
}

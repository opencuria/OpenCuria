/**
 * A typed OpenCuriaClient double for tests in every workspace: a real client
 * whose requests fail loudly, with the members a test replaces layered over it.
 */
import {
  createClient,
  type CreateClientOptions,
  type OpenCuriaClient,
} from "./client";

/** Per namespace, the members a test replaces (mocked methods, fixed values). */
type ClientOverrides = {
  [K in keyof OpenCuriaClient]?: Partial<OpenCuriaClient[K]>;
};

const UNEXPECTED =
  "buildClient: unexpected request; replace the method in the test";

/**
 * The test's *members* object itself, falling back to *base* for everything it
 * lacks: later changes a test makes to its object (a flag it flips) show, and
 * its own values shadow a class's getters.
 */
function layered<T extends object>(base: T, members: Partial<T>): T {
  Object.setPrototypeOf(members, base);
  // Every member of T is now either the test's own or inherited from base.
  return members as T;
}

function replace<K extends keyof OpenCuriaClient>(
  client: OpenCuriaClient,
  key: K,
  members: Partial<OpenCuriaClient[K]> | undefined,
): void {
  if (members !== undefined) client[key] = layered(client[key], members);
}

/**
 * @internal Test fixture. A client whose own methods reject every request
 * and never open a socket; `overrides` replace members per namespace. A test
 * that mocks `createClient` passes the real one as `create`.
 */
export function buildClient(
  overrides: ClientOverrides = {},
  create: (options: CreateClientOptions) => OpenCuriaClient = createClient,
): OpenCuriaClient {
  const client = create({
    apiBaseUrl: "https://server.test/api/v1",
    wsBaseUrl: "wss://server.test",
    getAccessToken: () => "access",
    getRefreshToken: () => "refresh",
    setTokens: () => undefined,
    getOrganizationId: () => "org-1",
    onAuthenticationExpired: () => undefined,
    fetch: () => Promise.reject(new Error(UNEXPECTED)),
    socketFactory: () => {
      throw new Error(UNEXPECTED);
    },
  });
  for (const key of Object.keys(overrides)) {
    if (isNamespace(client, key)) replace(client, key, overrides[key]);
  }
  return client;
}

function isNamespace(
  client: OpenCuriaClient,
  key: string,
): key is keyof OpenCuriaClient {
  return Object.hasOwn(client, key);
}

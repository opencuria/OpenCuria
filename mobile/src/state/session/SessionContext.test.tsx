import React from "react";
import { act, render, waitFor } from "@testing-library/react-native";
import { createClient } from "@opencuria/client/client";
import { buildClient } from "@opencuria/client/client.fixtures";
import { realCreateClient } from "./session.fixtures";
import type {
  CreateClientOptions,
  OpenCuriaClient,
} from "@opencuria/client/client";
import type { AuthUser, TokenPair } from "@opencuria/client/types/account";
import { ConnectionError } from "@opencuria/client/connection";
import * as SecureStore from "expo-secure-store";
import { SessionScope, useSession } from "./SessionContext";
import { actAsync } from "../../ui/testing.fixtures";

jest.mock("@opencuria/client/client", () => ({ createClient: jest.fn() }));
jest.mock("expo-secure-store", () => ({
  getItemAsync: jest.fn().mockResolvedValue(null),
  setItemAsync: jest.fn().mockResolvedValue(undefined),
  deleteItemAsync: jest.fn().mockResolvedValue(undefined),
}));
const mockSaved = {
  loadProfile: jest.fn(),
  saveProfile: jest.fn(),
};
const mockStore = {
  account: jest.fn(() => mockSaved),
  clear: jest.fn(),
};
jest.mock("../../offline/offlineStore", () => ({
  offlineStore: () => mockStore,
}));
const mockNetwork = new Set<(connected: boolean) => void>();
jest.mock("../../offline/connectivity", () => ({
  ...jest.requireActual<typeof import("../../offline/connectivity")>(
    "../../offline/connectivity",
  ),
  watchNetwork: (listener: (connected: boolean) => void) => {
    mockNetwork.add(listener);
    return () => mockNetwork.delete(listener);
  },
}));

type SessionValue = ReturnType<typeof useSession>;

const mockCreateClient = jest.mocked(createClient);
const SESSION_KEY = "opencuria.auth-session.v2";

const orgA = {
  id: "org-a",
  name: "A",
  slug: "a",
  role: "owner",
  created_at: "now",
};
const orgB = { ...orgA, id: "org-b", name: "B", slug: "b" };
const profile: AuthUser = {
  id: 7,
  email: "user@example.test",
  first_name: "User",
  last_name: "",
  is_instance_admin: false,
  has_password: true,
  organizations: [orgA, orgB],
};
/** A saved sign-in without the account id. */
const savedSignIn = JSON.stringify({
  serverUrl: "https://curia.example",
  accessToken: "a",
  refreshToken: "r",
  organizationId: "org-a",
});

/** A client double: the methods the session calls, as typed mocks. */
interface ClientDouble {
  client: OpenCuriaClient;
  login: jest.Mock<Promise<TokenPair>, [string, string]>;
  me: jest.Mock<Promise<AuthUser>, []>;
  refreshAccessToken: jest.Mock<Promise<boolean>, []>;
  connect: jest.Mock<undefined, []>;
  dispose: jest.Mock<undefined, []>;
  /** A refresh rejects the sign-in (the client's expiry callback runs). */
  expireOnRefresh: boolean;
}

function makeClient(
  options: { me?: ClientDouble["me"]; expireOnRefresh?: boolean } = {},
): ClientDouble {
  const login = jest.fn<Promise<TokenPair>, [string, string]>();
  const me =
    options.me ?? jest.fn<Promise<AuthUser>, []>().mockResolvedValue(profile);
  const refreshAccessToken = jest
    .fn<Promise<boolean>, []>()
    .mockResolvedValue(false);
  const connect = jest.fn<undefined, []>();
  const dispose = jest.fn<undefined, []>();
  const client = buildClient(
    {
      auth: { login, me },
      api: { refreshAccessToken },
      instance: {
        version: jest
          .fn<Promise<{ version: string; major: number }>, []>()
          .mockResolvedValue({ version: "1.0", major: 1 }),
      },
      realtime: {
        connect,
        setActive: jest.fn(),
        dispose,
        on: jest.fn(() => jest.fn()),
        isConnected: false,
      },
    },
    realCreateClient,
  );
  return {
    client,
    login,
    me,
    refreshAccessToken,
    connect,
    dispose,
    expireOnRefresh: options.expireOnRefresh ?? false,
  };
}

/** Clients the next sign-ins get, in order. */
const clients: ClientDouble[] = [];

/** Binds a double's login and refresh to the options the session passed. */
function bindClient(options: CreateClientOptions): OpenCuriaClient {
  const instance = clients.shift();
  if (!instance) throw new Error("No mock client provided");
  instance.login.mockImplementation(async () => {
    const tokens = { access_token: "access", refresh_token: "refresh" };
    await options.setTokens(tokens);
    return tokens;
  });
  instance.refreshAccessToken.mockImplementation(() => {
    if (instance.expireOnRefresh) options.onAuthenticationExpired();
    return Promise.resolve(false);
  });
  return instance.client;
}

function rejectedProfile(): ClientDouble["me"] {
  return jest
    .fn<Promise<AuthUser>, []>()
    .mockRejectedValue({ status: 401, message: "Unauthorized" });
}

function Harness({
  onValue,
}: {
  onValue: (value: SessionValue) => void;
}): React.JSX.Element {
  const value = useSession();
  React.useEffect(() => {
    onValue(value);
  }, [value, onValue]);
  return <></>;
}

/** Records every session value a root publishes. */
function sessionRecorder() {
  const onValue = jest.fn<undefined, [SessionValue]>();
  const latest = (): SessionValue => {
    const value = onValue.mock.lastCall?.[0];
    if (!value) throw new Error("No session value yet");
    return value;
  };
  return { onValue, latest };
}

/**
 * Render the first React root, which owns the session, and wait until it
 * finished booting.
 */
async function renderBooted() {
  const recorder = sessionRecorder();
  const view = render(
    <SessionScope>
      <Harness onValue={recorder.onValue} />
    </SessionScope>,
  );
  await waitFor(() => {
    expect(recorder.latest().booting).toBe(false);
  });
  return { ...recorder, view };
}

async function signIn(
  latest: () => SessionValue,
  serverUrl = "https://curia.example",
): Promise<void> {
  await act(async () => {
    await latest().login(serverUrl, "user@example.test", "secret");
  });
}

function deferred<T>() {
  let resolve: (value: T) => void = () => undefined;
  let reject: (reason?: unknown) => void = () => undefined;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function emitNetwork(connected: boolean): void {
  for (const listener of mockNetwork) listener(connected);
}

describe("SessionScope", () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });

  beforeEach(() => {
    jest.clearAllMocks();
    mockNetwork.clear();
    mockSaved.loadProfile.mockResolvedValue(null);
    mockSaved.saveProfile.mockResolvedValue(undefined);
    mockStore.clear.mockResolvedValue(undefined);
    jest.mocked(SecureStore.getItemAsync).mockResolvedValue(null);
    jest.mocked(SecureStore.setItemAsync).mockResolvedValue(undefined);
    jest.mocked(SecureStore.deleteItemAsync).mockResolvedValue(undefined);
    clients.length = 0;
    mockCreateClient.mockImplementation(bindClient);
  });

  it("logs in, persists tokens, selects the first organization, and disposes on org change/sign out", async () => {
    const first = makeClient();
    clients.push(first);
    const { latest } = await renderBooted();

    await signIn(latest, "https://curia.example/api/v1/");
    expect(first.login).toHaveBeenCalledWith("user@example.test", "secret");
    expect(first.me).toHaveBeenCalledTimes(1);
    expect(SecureStore.setItemAsync).toHaveBeenCalledWith(
      SESSION_KEY,
      expect.stringContaining('"accessToken":"access"'),
      expect.anything(),
    );
    expect(latest().user?.email).toBe("user@example.test");
    // The account id lets installed apps open while the server is offline.
    expect(SecureStore.setItemAsync).toHaveBeenLastCalledWith(
      SESSION_KEY,
      expect.stringContaining('"userId":7'),
      expect.anything(),
    );
    expect(first.connect).toHaveBeenCalled();

    const second = makeClient();
    clients.push(second);
    await act(async () => {
      await latest().selectOrganization("org-b");
    });
    expect(first.dispose).toHaveBeenCalledTimes(1);
    expect(latest().session?.organizationId).toBe("org-b");
    expect(second.connect).toHaveBeenCalled();

    await act(async () => {
      await latest().signOut();
    });
    expect(second.dispose).toHaveBeenCalledTimes(1);
    expect(latest().session).toBeNull();
    expect(SecureStore.deleteItemAsync).toHaveBeenCalledWith(SESSION_KEY);
  });

  it("reports a sign-in while it runs and ends it when the server rejects it", async () => {
    const double = makeClient();
    clients.push(double);
    const answer = deferred<never>();
    mockCreateClient.mockImplementation(() => {
      const instance = clients.shift();
      if (!instance) throw new Error("No mock client provided");
      instance.login.mockReturnValue(answer.promise);
      return instance.client;
    });
    const { latest } = await renderBooted();
    expect(latest().signingIn).toBe(false);

    let signingIn: Promise<void> = Promise.resolve();
    act(() => {
      signingIn = latest().login(
        "https://curia.example",
        "user@example.test",
        "wrong",
      );
    });
    expect(latest()).toMatchObject({ signingIn: true, booting: true });

    await act(async () => {
      answer.reject(
        Object.assign(new Error("Invalid email or password."), { status: 401 }),
      );
      await signingIn;
    });
    expect(latest()).toMatchObject({
      signingIn: false,
      booting: false,
      session: null,
      user: null,
      error: "Invalid email or password.",
    });
  });

  it("preserves a saved session when profile returns 401 but refresh is unavailable offline", async () => {
    clients.push(makeClient({ me: rejectedProfile() }));
    jest.mocked(SecureStore.getItemAsync).mockResolvedValue(savedSignIn);
    const { latest } = await renderBooted();
    expect(latest().session?.refreshToken).toBe("r");
    expect(latest().sessionExpired).toBe(false);
    expect(latest().error).toMatch(/retry/i);
    expect(SecureStore.deleteItemAsync).not.toHaveBeenCalled();
  });

  it("ignores a stale profile response after sign out and disposes the client on unmount", async () => {
    jest.mocked(SecureStore.getItemAsync).mockResolvedValue(savedSignIn);
    const me = deferred<AuthUser>();
    const double = makeClient({
      me: jest.fn<Promise<AuthUser>, []>(() => me.promise),
    });
    clients.push(double);
    const { onValue, latest } = sessionRecorder();
    const screen = render(
      <SessionScope>
        <Harness onValue={onValue} />
      </SessionScope>,
    );
    await waitFor(() => {
      expect(double.me).toHaveBeenCalled();
    });
    await act(async () => {
      await latest().signOut();
    });
    await act(async () => {
      me.resolve(profile);
      await me.promise;
    });
    expect(latest().session).toBeNull();
    screen.unmount();
    expect(double.dispose).toHaveBeenCalled();
  });

  it("returns to login when an explicit refresh rejection expires authentication", async () => {
    clients.push(makeClient({ me: rejectedProfile(), expireOnRefresh: true }));
    jest.mocked(SecureStore.getItemAsync).mockResolvedValue(savedSignIn);
    const { latest } = await renderBooted();
    expect(latest().sessionExpired).toBe(true);
    expect(latest().session).toBeNull();
    expect(SecureStore.deleteItemAsync).toHaveBeenCalledWith(SESSION_KEY);
    // Saved chats need a valid sign-in.
    expect(mockStore.clear).toHaveBeenCalled();
    expect(latest().offline).toBe(false);
  });

  it("waits for device revocation before clearing auth and keeps failure retryable", async () => {
    clients.push(makeClient());
    const { latest } = await renderBooted();
    await signIn(latest);
    const pending = deferred<undefined>();
    const revoke = jest
      .fn<Promise<void>, []>()
      .mockImplementationOnce(() => pending.promise)
      .mockResolvedValueOnce(undefined);
    latest().registerSignOutCleanup({ run: revoke, undo: jest.fn() });
    let signingOut: Promise<void> = Promise.resolve();
    await actAsync(() => {
      signingOut = latest().signOut();
    });
    expect(latest().session).not.toBeNull();
    expect(SecureStore.deleteItemAsync).not.toHaveBeenCalled();
    await act(async () => {
      pending.reject(new Error("Reconnect to revoke notifications"));
      await signingOut;
    });
    expect(latest().session).not.toBeNull();
    expect(latest().error).toMatch(/Reconnect/);
    await act(async () => {
      await latest().signOut();
    });
    expect(latest().session).toBeNull();
    expect(revoke).toHaveBeenCalledTimes(2);
  });

  const savedSession = JSON.stringify({
    serverUrl: "https://curia.example",
    accessToken: "a",
    refreshToken: "r",
    organizationId: "org-a",
    userId: 7,
  });
  const savedProfile = {
    user: { ...profile, first_name: "Saved" },
    organizations: [orgA],
    savedAt: "2026-11-06T00:00:00Z",
  };

  it("opens what this device saved when the server is unreachable, then reconnects", async () => {
    jest.mocked(SecureStore.getItemAsync).mockResolvedValue(savedSession);
    mockSaved.loadProfile.mockResolvedValue(savedProfile);
    const double = makeClient({
      me: jest
        .fn<Promise<AuthUser>, []>()
        .mockRejectedValueOnce(new ConnectionError())
        .mockResolvedValue(profile),
    });
    clients.push(double);
    const { latest } = await renderBooted();
    expect(mockStore.account).toHaveBeenCalledWith(
      "https://curia.example/api/v1|org-a|7",
    );
    expect(latest()).toMatchObject({
      offline: true,
      error: null,
      user: { first_name: "Saved" },
    });
    expect(double.connect).not.toHaveBeenCalled();

    // The network returns: the server answers again and takes over.
    await actAsync(() => {
      emitNetwork(true);
    });
    await waitFor(() => {
      expect(latest().offline).toBe(false);
    });
    expect(latest().user?.first_name).toBe("User");
    expect(double.connect).toHaveBeenCalled();
  });

  it("saves the profile for offline use and goes offline when the network is lost", async () => {
    clients.push(makeClient());
    const { latest } = await renderBooted();
    await signIn(latest);
    expect(mockStore.account).toHaveBeenCalledWith(
      "https://curia.example/api/v1|org-a|7",
    );
    expect(mockSaved.saveProfile).toHaveBeenCalledWith(profile, [orgA, orgB]);

    await actAsync(() => {
      emitNetwork(false);
    });
    expect(latest()).toMatchObject({
      offline: true,
      user: { email: "user@example.test" },
    });

    // Signing out deletes what was saved for offline use.
    await act(async () => {
      await latest().signOut();
    });
    expect(mockStore.clear).toHaveBeenCalled();
    expect(latest()).toMatchObject({ offline: false, session: null });
  });

  it("shares one session between React roots and hands it over when the owner goes", async () => {
    const owner = makeClient();
    const successor = makeClient();
    clients.push(owner, successor);
    const main = await renderBooted();
    await signIn(main.latest);
    // The companion over an open app relays the owner's session: same client.
    const companion = sessionRecorder();
    render(
      <SessionScope>
        <Harness onValue={companion.onValue} />
      </SessionScope>,
    );
    await waitFor(() => {
      expect(companion.latest().client).toBe(owner.client);
    });
    expect(companion.latest().user?.email).toBe("user@example.test");
    expect(mockCreateClient).toHaveBeenCalledTimes(1);

    // Without the owner, the companion signs in from the saved session.
    const [, stored] =
      jest.mocked(SecureStore.setItemAsync).mock.lastCall ?? [];
    jest.mocked(SecureStore.getItemAsync).mockResolvedValue(stored ?? null);
    main.view.unmount();
    await waitFor(() => {
      expect(companion.latest().client).toBe(successor.client);
    });
    await waitFor(() => {
      expect(companion.latest().user?.email).toBe("user@example.test");
    });
  });
});

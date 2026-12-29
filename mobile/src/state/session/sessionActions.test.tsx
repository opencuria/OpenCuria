import { act, renderHook, waitFor } from "@testing-library/react-native";
import {
  createClient,
  type CreateClientOptions,
  type OpenCuriaClient,
} from "@opencuria/client/client";
import type {
  AuthUser,
  ProfileUpdateInput,
} from "@opencuria/client/types/account";
import { ConnectionError } from "@opencuria/client/connection";
import * as SecureStore from "expo-secure-store";
import { AppState, type AppStateStatus } from "react-native";
import { mockClient } from "../../settings/testUtils";
import {
  orgA,
  orgB,
  profile,
  realCreateClient,
  sessionHandles,
  signedIn,
} from "./session.fixtures";
import { useSessionActions } from "./sessionActions";
import { SessionAuth } from "./sessionAuth";

type Fixtures = typeof import("./session.fixtures");

jest.mock("@opencuria/client/client", () =>
  jest.requireActual<Fixtures>("./session.fixtures").clientModule(),
);
jest.mock("expo-secure-store", () =>
  jest.requireActual<Fixtures>("./session.fixtures").secureStoreModule(),
);
jest.mock("expo-constants", () => ({
  __esModule: true,
  default: { expoConfig: { extra: { opencuriaVersion: "1.4" } } },
}));
jest.mock("../../voice/voiceClipStore", () => ({ clearVoiceClips: jest.fn() }));
const mockAccount = {
  logout: jest.fn<Promise<void>, [AbortSignal?]>(),
  endAllSessions: jest.fn<Promise<void>, []>(),
  updateProfile: jest.fn((input: ProfileUpdateInput) =>
    Promise.resolve({ ...profile, first_name: input.first_name ?? "" }),
  ),
  changePassword: jest.fn(() =>
    Promise.resolve({ access_token: "a2", refresh_token: "r2" }),
  ),
};
const mockSaved = {
  loadProfile: jest.fn(() => Promise.resolve(null as unknown)),
  saveProfile: jest.fn(() => Promise.resolve()),
};
jest.mock("../../offline/offlineStore", () => ({
  offlineStore: () => ({
    account: () => mockSaved,
    clear: () => Promise.resolve(),
  }),
}));

const SESSION_KEY = "opencuria.auth-session.v2";
const unreachable = () => new ConnectionError();
const answered = (message: string, status: number) =>
  Object.assign(new Error(message), { status });

/** The clients `createClient` made, newest last, with their options and mocks. */
const made: {
  client: OpenCuriaClient;
  options: CreateClientOptions;
  mocks: ReturnType<typeof clientMocks>;
}[] = [];
const latest = () => {
  const entry = made.at(-1);
  if (!entry) throw new Error("no client made");
  return entry;
};

function clientMocks(options: CreateClientOptions) {
  return {
    me: jest.fn(() => Promise.resolve(profile)),
    login: jest.fn(async () => {
      await options.setTokens({ access_token: "a1", refresh_token: "r1" });
      return { access_token: "a1", refresh_token: "r1" };
    }),
    refresh: jest.fn(() => Promise.resolve(true)),
    connect: jest.fn(),
    version: jest.fn(() => Promise.resolve({ version: "1.4", major: 1 })),
    create: jest.fn((name: string) =>
      Promise.resolve({
        ...orgA,
        id: "org-new",
        name,
        image_versions_to_keep: 1,
        workspace_auto_stop_timeout_minutes: null,
      }),
    ),
  };
}

function fakeClient(options: CreateClientOptions): OpenCuriaClient {
  const mocks = clientMocks(options);
  const client = mockClient(
    {
      auth: { me: mocks.me, login: mocks.login },
      api: { refreshAccessToken: mocks.refresh },
      realtime: { connect: mocks.connect },
      instance: { version: mocks.version },
      organizations: { create: mocks.create },
      account: mockAccount,
    },
    realCreateClient,
  );
  made.push({ client, options, mocks });
  return client;
}

function saveSessionInStore(session: object | null) {
  jest
    .mocked(SecureStore.getItemAsync)
    .mockResolvedValue(session === null ? null : JSON.stringify(session));
}

function setup({ organizations = [orgA, orgB] } = {}) {
  const handles = sessionHandles();
  const disposeScope = jest.fn();
  const revokeDevices = jest.fn(() => Promise.resolve(true));
  const restoreDevices = jest.fn();
  const auth = new SessionAuth(handles, disposeScope);
  const hook = renderHook(() =>
    useSessionActions(
      { handles, disposeScope, revokeDevices, restoreDevices, auth },
      organizations,
    ),
  );
  return { handles, disposeScope, revokeDevices, restoreDevices, hook };
}

/** A setup that restored the saved sign-in and went live. */
async function restored() {
  saveSessionInStore(signedIn());
  const parts = setup();
  await waitFor(() => {
    expect(parts.handles.values.booting).toBe(false);
  });
  return parts;
}

beforeEach(() => {
  made.length = 0;
  jest.mocked(createClient).mockReset().mockImplementation(fakeClient);
  jest.mocked(SecureStore.setItemAsync).mockReset().mockResolvedValue();
  jest.mocked(SecureStore.deleteItemAsync).mockReset().mockResolvedValue();
  saveSessionInStore(null);
  mockSaved.loadProfile.mockReset().mockResolvedValue(null);
  mockAccount.logout.mockReset().mockResolvedValue();
  mockAccount.endAllSessions.mockReset().mockResolvedValue();
});

describe("restoring the saved sign-in", () => {
  it("finishes booting signed out without a saved sign-in", async () => {
    const { handles } = setup();
    await waitFor(() => {
      expect(handles.values.booting).toBe(false);
    });
    expect(made).toHaveLength(0);
  });

  it("reads the profile and goes live", async () => {
    const { handles } = await restored();
    expect(SecureStore.getItemAsync).toHaveBeenCalledWith(SESSION_KEY);
    expect(latest().options.apiBaseUrl).toBe("https://curia.example/api/v1");
    expect(latest().mocks.connect).toHaveBeenCalledTimes(1);
    expect(handles.values).toMatchObject({
      user: profile,
      error: null,
      offline: false,
    });
  });

  it("refuses a saved server URL that is no longer valid and reports a broken store", async () => {
    saveSessionInStore(signedIn({ serverUrl: "http://public.example.com" }));
    const invalid = setup();
    await waitFor(() => {
      expect(invalid.handles.values.error).toBe(
        "The saved server URL is invalid. Sign in with a valid server URL.",
      );
    });
    expect(invalid.handles.values.booting).toBe(false);
    jest
      .mocked(SecureStore.getItemAsync)
      .mockRejectedValueOnce(new Error("Keychain locked"));
    const broken = setup();
    await waitFor(() => {
      expect(broken.handles.values.error).toBe("Keychain locked");
    });
    expect(broken.handles.values.booting).toBe(false);
  });

  describe("on a phone locked when the app starts in the background", () => {
    // jest's AppState is not "active": the app runs in the background.
    const listeners = new Set<(state: AppStateStatus) => void>();
    const locked = () =>
      new Error(
        "Calling the 'getValueWithKeyAsync' function has failed\n→ Caused by: KeyChainException: User interaction is not allowed.",
      );

    beforeEach(() => {
      listeners.clear();
      jest
        .spyOn(AppState, "addEventListener")
        .mockImplementation((_, listener) => {
          listeners.add(listener);
          return {
            remove: () => {
              listeners.delete(listener);
            },
          };
        });
      saveSessionInStore(signedIn());
      jest.mocked(SecureStore.getItemAsync).mockRejectedValueOnce(locked());
    });

    afterEach(() => {
      jest.restoreAllMocks();
    });

    it("keeps booting without an error and restores once the app is opened", async () => {
      const { handles } = setup();
      await waitFor(() => {
        expect(listeners.size).toBe(1);
      });
      expect(handles.values).toMatchObject({ booting: true, error: null });
      expect(made).toHaveLength(0);
      act(() => {
        for (const listener of [...listeners]) listener("active");
      });
      await waitFor(() => {
        expect(handles.values.booting).toBe(false);
      });
      expect(handles.values).toMatchObject({ user: profile, error: null });
      expect(listeners.size).toBe(0);
    });

    it("stops waiting when the provider unmounts", async () => {
      const { hook } = setup();
      await waitFor(() => {
        expect(listeners.size).toBe(1);
      });
      hook.unmount();
      expect(listeners.size).toBe(0);
    });
  });

  it("shows saved data when the server cannot be reached, else the reason", async () => {
    jest.mocked(createClient).mockImplementation((options) => {
      const client = fakeClient(options);
      latest().mocks.me.mockRejectedValue(unreachable());
      return client;
    });
    saveSessionInStore(signedIn());
    const unsaved = setup();
    await waitFor(() => {
      expect(unsaved.handles.values.error).toBe(
        "The server did not answer. Check your connection and try again.",
      );
    });
    mockSaved.loadProfile.mockResolvedValue({
      user: profile,
      organizations: [orgA],
    });
    const saved = setup();
    await waitFor(() => {
      expect(saved.handles.values.offline).toBe(true);
    });
    expect(saved.handles.values).toMatchObject({
      user: profile,
      error: null,
      booting: false,
    });
  });

  it("shows saved data while a slow server answers, then goes live", async () => {
    jest.useFakeTimers();
    let answer: (user: AuthUser) => void = () => undefined;
    jest.mocked(createClient).mockImplementation((options) => {
      const client = fakeClient(options);
      latest().mocks.me.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            answer = resolve;
          }),
      );
      return client;
    });
    mockSaved.loadProfile.mockResolvedValue({
      user: profile,
      organizations: [orgA],
    });
    saveSessionInStore(signedIn());
    const { handles } = setup();
    await act(async () => {
      await jest.advanceTimersByTimeAsync(5000);
    });
    expect(handles.values).toMatchObject({ offline: true, booting: false });
    await act(async () => {
      answer(profile);
      await jest.advanceTimersByTimeAsync(0);
    });
    expect(handles.values.offline).toBe(false);
    expect(latest().mocks.connect).toHaveBeenCalledTimes(1);
    jest.useRealTimers();
  });

  it("stops applying the restore once the provider unmounted", async () => {
    saveSessionInStore(signedIn());
    const { handles, hook } = setup();
    hook.unmount();
    await act(async () => {
      await Promise.resolve();
    });
    expect(made).toHaveLength(0);
    expect(handles.values.booting).toBe(true);
  });
});

describe("login", () => {
  it("signs in with the trimmed email and goes live with the new tokens", async () => {
    const { handles, hook, disposeScope } = setup();
    await act(() =>
      hook.result.current.actions.login(
        "curia.example",
        " ada@example.com ",
        "pw",
      ),
    );
    expect(latest().mocks.login).toHaveBeenCalledWith("ada@example.com", "pw");
    expect(disposeScope).toHaveBeenCalled();
    expect(handles.values).toMatchObject({
      session: {
        serverUrl: "https://curia.example",
        accessToken: "a1",
        userId: 7,
      },
      user: profile,
      booting: false,
      signingIn: false,
      error: null,
    });
    expect(latest().mocks.connect).toHaveBeenCalledTimes(1);
  });

  it("refuses an invalid server URL without signing in", async () => {
    const { handles, hook } = setup();
    await act(() => hook.result.current.actions.login("  ", "a@b.c", "pw"));
    expect(handles.values.error).toBe("Enter your OpenCuria server URL.");
    expect(made).toHaveLength(0);
  });

  it("explains an unreachable server and forgets the half-made sign-in", async () => {
    jest.mocked(createClient).mockImplementation((options) => {
      const client = fakeClient(options);
      latest().mocks.login.mockRejectedValue(unreachable());
      return client;
    });
    const { handles, hook, disposeScope } = setup();
    await act(() =>
      hook.result.current.actions.login("https://curia.example", "a@b.c", "pw"),
    );
    expect(handles.values).toMatchObject({
      error:
        "Can't reach curia.example. Check the address and your connection.",
      session: null,
      booting: false,
      signingIn: false,
    });
    expect(disposeScope).toHaveBeenCalledTimes(2);
  });

  it("shows the server's refusal and keeps a session whose tokens arrived", async () => {
    jest
      .mocked(createClient)
      .mockImplementationOnce((options) => {
        const client = fakeClient(options);
        latest().mocks.login.mockRejectedValue(answered("Wrong password", 400));
        return client;
      })
      .mockImplementationOnce((options) => {
        const client = fakeClient(options);
        latest().mocks.me.mockRejectedValue(answered("Profile failed", 500));
        return client;
      });
    const refused = setup();
    await act(() =>
      refused.hook.result.current.actions.login(
        "https://curia.example",
        "a@b.c",
        "x",
      ),
    );
    expect(refused.handles.values).toMatchObject({
      error: "Wrong password",
      session: null,
    });
    await act(() =>
      refused.hook.result.current.actions.login(
        "https://curia.example",
        "a@b.c",
        "pw",
      ),
    );
    expect(refused.handles.values.error).toBe("Profile failed");
    expect(refused.handles.values.session?.accessToken).toBe("a1");
  });

  it("explains a refusal by a server this app does not work with", async () => {
    jest.mocked(createClient).mockImplementation((options) => {
      const client = fakeClient(options);
      const { login, version } = latest().mocks;
      login.mockRejectedValue(answered("Unknown field: device", 422));
      version.mockResolvedValue({ version: "2.0", major: 2 });
      return client;
    });
    const { handles, hook } = setup();
    await act(() =>
      hook.result.current.actions.login("https://curia.example", "a@b.c", "pw"),
    );
    expect(handles.values.error).toMatch(/^Please update the app\. .* 2\.0/);

    // Without an answer about its version, the refusal itself shows.
    jest.mocked(createClient).mockImplementation((options) => {
      const client = fakeClient(options);
      const { login, version } = latest().mocks;
      login.mockRejectedValue(answered("Wrong password", 400));
      version.mockRejectedValue(unreachable());
      return client;
    });
    await act(() =>
      hook.result.current.actions.login("https://curia.example", "a@b.c", "pw"),
    );
    expect(handles.values.error).toBe("Wrong password");
  });
});

describe("retry, reconnect and sign-out", () => {
  it("clears the error without a sign-in", async () => {
    const { handles, hook } = setup();
    handles.setError("Old");
    await act(() => hook.result.current.actions.retry());
    expect(handles.values.error).toBeNull();
  });

  it("reads the profile again and ends a sign-in the server rejects", async () => {
    const { handles, hook } = await restored();
    jest.mocked(latest().mocks.me).mockRejectedValueOnce(new Error("Busy"));
    await act(() => hook.result.current.actions.retry());
    expect(handles.values).toMatchObject({ error: "Busy", booting: false });
    latest().mocks.me.mockResolvedValueOnce(profile);
    await act(() => hook.result.current.actions.retry());
    expect(handles.values.error).toBeNull();
    const unauthorized = Object.assign(new Error("Unauthorized"), {
      status: 401,
    });
    jest
      .mocked(latest().mocks.me)
      .mockRejectedValueOnce(unauthorized)
      .mockRejectedValueOnce(unauthorized);
    await act(() => hook.result.current.actions.retry());
    expect(handles.values).toMatchObject({
      sessionExpired: true,
      session: null,
    });
  });

  it("probes the server once at a time while offline and goes back online", async () => {
    const { handles, hook } = await restored();
    handles.setOffline(true);
    let answer: (user: AuthUser) => void = () => undefined;
    latest().mocks.me.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    let first: Promise<void> = Promise.resolve();
    let second: Promise<void> = Promise.resolve();
    act(() => {
      first = hook.result.current.actions.reconnect();
      second = hook.result.current.actions.retry();
    });
    expect(handles.values.reconnecting).toBe(true);
    await act(async () => {
      answer(profile);
      await Promise.all([first, second]);
    });
    expect(latest().mocks.me).toHaveBeenCalledTimes(2);
    expect(handles.values).toMatchObject({
      reconnecting: false,
      offline: false,
    });
    expect(latest().mocks.connect).toHaveBeenCalledTimes(2);
  });

  it("keeps trying offline and does nothing while online", async () => {
    const { handles, hook } = await restored();
    await act(() => hook.result.current.actions.reconnect());
    expect(handles.values.reconnecting).toBe(false);
    handles.setOffline(true);
    latest().mocks.me.mockRejectedValueOnce(unreachable());
    await act(() => hook.result.current.actions.reconnect());
    expect(handles.values).toMatchObject({
      offline: true,
      reconnecting: false,
    });
  });

  it("signs out only after the devices were revoked", async () => {
    const { handles, hook, revokeDevices } = await restored();
    revokeDevices.mockResolvedValueOnce(false);
    await act(() => hook.result.current.actions.signOut());
    expect(handles.values.user).toBe(profile);
    await act(() => hook.result.current.actions.signOut());
    expect(handles.values).toMatchObject({
      user: null,
      session: null,
      error: null,
    });
    expect(SecureStore.deleteItemAsync).toHaveBeenCalledWith(SESSION_KEY);
  });

  it("ends the session on the server after revoking the devices and before forgetting it", async () => {
    const { handles, hook, revokeDevices } = await restored();
    const steps: string[] = [];
    revokeDevices.mockImplementationOnce(() => {
      steps.push("revoke");
      return Promise.resolve(true);
    });
    mockAccount.logout.mockImplementationOnce((signal) => {
      steps.push(signal ? "logout" : "logout without a deadline");
      return Promise.resolve();
    });
    jest.mocked(SecureStore.deleteItemAsync).mockImplementationOnce(() => {
      steps.push("clear");
      return Promise.resolve();
    });
    await act(() => hook.result.current.actions.signOut());
    expect(steps).toEqual(["revoke", "logout", "clear"]);
    expect(handles.values).toMatchObject({ user: null, session: null });
  });

  it("signs out here when the server refuses or does not answer in time", async () => {
    const { handles, hook } = await restored();
    mockAccount.logout.mockRejectedValueOnce(unreachable());
    await act(() => hook.result.current.actions.signOut());
    expect(handles.values).toMatchObject({ user: null, error: null });

    const silent = await restored();
    jest.useFakeTimers();
    mockAccount.logout.mockImplementationOnce(
      (signal) =>
        new Promise((_, reject) => {
          signal?.addEventListener("abort", () => {
            reject(new Error("Aborted"));
          });
        }),
    );
    await act(async () => {
      const signingOut = silent.hook.result.current.actions.signOut();
      await jest.advanceTimersByTimeAsync(3000);
      await signingOut;
    });
    jest.useRealTimers();
    expect(silent.handles.values).toMatchObject({ user: null, session: null });
  });

  it("reports a saved session it could not clear on sign-out", async () => {
    const { handles, hook } = await restored();
    jest
      .mocked(SecureStore.deleteItemAsync)
      .mockRejectedValueOnce(new Error("Keychain locked"));
    await act(() => hook.result.current.actions.signOut());
    expect(handles.values.error).toBe("Keychain locked");
  });
});

describe("organizations", () => {
  it("switches to a listed organization with a new client", async () => {
    const { handles, hook, revokeDevices } = await restored();
    await act(() => hook.result.current.selectOrganization("org-b"));
    expect(revokeDevices).toHaveBeenCalledTimes(1);
    expect(made).toHaveLength(2);
    expect(latest().options.getOrganizationId()).toBe("org-b");
    expect(latest().mocks.connect).toHaveBeenCalledTimes(1);
    expect(handles.values).toMatchObject({
      session: { organizationId: "org-b" },
      booting: false,
      error: null,
    });
  });

  it("ignores an unlisted or the current organization and a failed revocation", async () => {
    const { hook, revokeDevices } = await restored();
    await act(() => hook.result.current.selectOrganization("org-x"));
    await act(() => hook.result.current.selectOrganization("org-a"));
    expect(revokeDevices).not.toHaveBeenCalled();
    revokeDevices.mockResolvedValueOnce(false);
    await act(() => hook.result.current.selectOrganization("org-b"));
    expect(made).toHaveLength(1);
  });

  it("reports a failed switch", async () => {
    const { handles, hook } = await restored();
    jest.mocked(createClient).mockImplementationOnce((options) => {
      const client = fakeClient(options);
      latest().mocks.me.mockRejectedValue(new Error("Forbidden"));
      return client;
    });
    await act(() => hook.result.current.selectOrganization("org-b"));
    expect(handles.values).toMatchObject({
      error: "Forbidden",
      booting: false,
    });
  });

  it("creates an organization and switches to it", async () => {
    const { handles, hook } = await restored();
    const lab = { ...orgA, id: "org-new", name: "Lab" };
    jest.mocked(createClient).mockImplementationOnce((options) => {
      const client = fakeClient(options);
      latest().mocks.me.mockResolvedValue({
        ...profile,
        organizations: [orgA, orgB, lab],
      });
      return client;
    });
    await act(() => hook.result.current.actions.createOrganization("Lab"));
    expect(made[0]?.mocks.create).toHaveBeenCalledWith("Lab");
    expect(handles.values.session?.organizationId).toBe("org-new");
    expect(handles.values.organizations).toEqual([orgA, orgB, lab]);
  });

  it("falls back to a listed organization when the fresh profile lacks the new one", async () => {
    const { handles, hook } = await restored();
    await act(() => hook.result.current.actions.createOrganization("Lab"));
    expect(handles.values.session?.organizationId).toBe("org-a");
  });

  it("refuses to create an organization signed out", async () => {
    const { hook } = setup();
    await expect(
      hook.result.current.actions.createOrganization("Lab"),
    ).rejects.toThrow("Sign in to create an organization.");
  });
});

describe("the account", () => {
  it("signs out every device, this one last", async () => {
    const { handles, hook, revokeDevices } = await restored();
    await act(() => hook.result.current.actions.signOutEverywhere());
    expect(revokeDevices).toHaveBeenCalledTimes(1);
    expect(mockAccount.endAllSessions).toHaveBeenCalledTimes(1);
    expect(mockAccount.logout).not.toHaveBeenCalled();
    expect(handles.values).toMatchObject({ user: null, session: null });
    expect(SecureStore.deleteItemAsync).toHaveBeenCalledWith(SESSION_KEY);
  });

  it("stays signed in when the other devices could not be signed out", async () => {
    const { handles, hook, revokeDevices, restoreDevices } = await restored();
    mockAccount.endAllSessions.mockRejectedValueOnce(new Error("Busy"));
    await act(async () => {
      await expect(
        hook.result.current.actions.signOutEverywhere(),
      ).rejects.toThrow("Busy");
    });
    expect(handles.values.user).toBe(profile);
    expect(restoreDevices).toHaveBeenCalledTimes(1);
    revokeDevices.mockResolvedValueOnce(false);
    await act(() => hook.result.current.actions.signOutEverywhere());
    expect(mockAccount.endAllSessions).toHaveBeenCalledTimes(1);
    expect(SecureStore.deleteItemAsync).not.toHaveBeenCalled();
  });

  it("shows a saved name at once and keeps it for offline use", async () => {
    const { handles, hook } = await restored();
    await act(() =>
      hook.result.current.actions.updateProfile({ first_name: "Grace" }),
    );
    expect(mockAccount.updateProfile).toHaveBeenCalledWith({
      first_name: "Grace",
    });
    expect(handles.values.user?.first_name).toBe("Grace");
    expect(mockSaved.saveProfile).toHaveBeenLastCalledWith(
      expect.objectContaining({ first_name: "Grace" }),
      [orgA, orgB],
    );
  });

  it("continues with the new session after a password change", async () => {
    const { handles, hook } = await restored();
    const notify = jest.spyOn(latest().client.api, "notifyTokensChanged");
    const input = { current_password: "old", new_password: "new" };
    await act(() => hook.result.current.actions.changePassword(input));
    expect(mockAccount.changePassword).toHaveBeenCalledWith(input);
    expect(handles.values.session).toMatchObject({
      accessToken: "a2",
      refreshToken: "r2",
    });
    expect(SecureStore.setItemAsync).toHaveBeenLastCalledWith(
      SESSION_KEY,
      expect.stringContaining('"accessToken":"a2"'),
      expect.anything(),
    );
    expect(notify).toHaveBeenCalledTimes(1);
  });

  it("keeps the tokens when the password could not be changed", async () => {
    const { handles, hook } = await restored();
    mockAccount.changePassword.mockRejectedValueOnce(
      answered("The current password is wrong.", 400),
    );
    await act(async () => {
      await expect(
        hook.result.current.actions.changePassword({
          current_password: "wrong",
          new_password: "new",
        }),
      ).rejects.toThrow("The current password is wrong.");
    });
    expect(handles.values.session?.accessToken).toBe("access");
  });

  it.each([
    ["updateProfile", "Sign in to change your name."],
    ["changePassword", "Sign in to change your password."],
    ["signOutEverywhere", "Sign in to sign out everywhere."],
  ] as const)("refuses %s signed out", async (action, message) => {
    const { hook } = setup();
    await expect(
      hook.result.current.actions[action]({
        current_password: "old",
        new_password: "new",
      }),
    ).rejects.toThrow(message);
  });
});

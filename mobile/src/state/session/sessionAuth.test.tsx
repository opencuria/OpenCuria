import {
  createClient,
  type CreateClientOptions,
  type OpenCuriaClient,
} from "@opencuria/client/client";
import type { AuthUser } from "@opencuria/client/types/account";
import { ConnectionError } from "@opencuria/client/connection";
import * as SecureStore from "expo-secure-store";
import { forgetAccounts } from "../../notifications/forgetAccounts";
import type { NativeAuthSession } from "../../platform/storage";
import { clearVoiceClips } from "../../voice/voiceClipStore";
import { mockClient } from "../../settings/testUtils";
import {
  orgA,
  orgB,
  profile,
  realCreateClient,
  sessionHandles,
  signedIn,
} from "./session.fixtures";
import { isUnauthorized, SessionAuth } from "./sessionAuth";

type Fixtures = typeof import("./session.fixtures");

jest.mock("@opencuria/client/client", () =>
  jest.requireActual<Fixtures>("./session.fixtures").clientModule(),
);
jest.mock("expo-secure-store", () =>
  jest.requireActual<Fixtures>("./session.fixtures").secureStoreModule(),
);
jest.mock("../../voice/voiceClipStore", () => ({ clearVoiceClips: jest.fn() }));
jest.mock("../../notifications/forgetAccounts", () => ({
  forgetAccounts: jest.fn(() => Promise.resolve()),
}));
const mockSaved = {
  loadProfile: jest.fn(),
  saveProfile: jest.fn(() => Promise.resolve()),
};
const mockStore = {
  account: jest.fn((scope: string) => (scope ? mockSaved : mockSaved)),
  clear: jest.fn(() => Promise.resolve()),
};
jest.mock("../../offline/offlineStore", () => ({
  offlineStore: () => mockStore,
}));

const SCOPE = "https://curia.example/api/v1|org-a|7";
const unauthorized = () =>
  Object.assign(new Error("Unauthorized"), { status: 401 });

/** The profile and refresh mocks of each {@link profileClient}. */
const doubles = new WeakMap<
  OpenCuriaClient,
  {
    me: jest.Mock<Promise<AuthUser>, []>;
    refresh: jest.Mock<Promise<boolean>, []>;
  }
>();

function mocksOf(client: OpenCuriaClient) {
  const mocks = doubles.get(client);
  if (!mocks) throw new Error("not a profile client");
  return mocks;
}

/** A client double whose profile and refresh answers the test sets. */
function profileClient(): OpenCuriaClient {
  const me = jest.fn(() => Promise.resolve(profile));
  const refresh = jest.fn(() => Promise.resolve(true));
  const client = mockClient(
    { auth: { me }, api: { refreshAccessToken: refresh } },
    realCreateClient,
  );
  doubles.set(client, { me, refresh });
  return client;
}

/** The session of an account the device does not know yet. */
function withoutUser(session: NativeAuthSession): NativeAuthSession {
  const copy = { ...session };
  delete copy.userId;
  return copy;
}

function setup() {
  const handles = sessionHandles();
  const disposeScope = jest.fn();
  const auth = new SessionAuth(handles, disposeScope);
  return { handles, disposeScope, auth };
}

/** The options `makeClient` gave the client last. */
function clientOptions(): CreateClientOptions {
  const options = jest.mocked(createClient).mock.lastCall?.[0];
  if (!options) throw new Error("no client created");
  return options;
}

beforeEach(() => {
  jest
    .mocked(createClient)
    .mockReset()
    .mockImplementation(() => profileClient());
  jest.mocked(SecureStore.setItemAsync).mockClear();
  jest.mocked(clearVoiceClips).mockClear();
  jest.mocked(forgetAccounts).mockClear();
  jest.mocked(SecureStore.deleteItemAsync).mockReset().mockResolvedValue();
  mockSaved.loadProfile.mockReset();
  mockSaved.saveProfile.mockClear();
  mockStore.account.mockClear();
  mockStore.clear.mockClear();
});

describe("isUnauthorized", () => {
  it("recognizes a 401 answer only", () => {
    expect(isUnauthorized(unauthorized())).toBe(true);
    expect(isUnauthorized({ status: 403 })).toBe(false);
    expect(isUnauthorized(null)).toBe(false);
    expect(isUnauthorized("401")).toBe(false);
  });
});

describe("makeClient", () => {
  it("binds the client to the current sign-in's tokens and server", () => {
    const { handles, auth } = setup();
    const session = signedIn();
    handles.setCurrentSession(session);
    const client = auth.makeClient(session, 0);
    expect(handles.clientRef.current).toBe(client);
    expect(handles.values.client).toBe(client);
    const options = clientOptions();
    expect(options).toMatchObject({
      apiBaseUrl: "https://curia.example/api/v1",
      wsBaseUrl: "https://curia.example",
    });
    expect(options.getAccessToken()).toBe("access");
    expect(options.getRefreshToken()).toBe("refresh");
    expect(options.getOrganizationId()).toBe("org-a");
    handles.generationRef.current += 1;
    expect(options.getAccessToken()).toBeNull();
    expect(options.getOrganizationId()).toBeNull();
  });

  it("stores refreshed tokens of the current sign-in only", async () => {
    const { handles, auth } = setup();
    const session = signedIn();
    handles.setCurrentSession(session);
    auth.makeClient(session, 0);
    await clientOptions().setTokens({
      access_token: "a2",
      refresh_token: "r2",
    });
    expect(handles.values.session).toMatchObject({
      accessToken: "a2",
      refreshToken: "r2",
    });
    expect(SecureStore.setItemAsync).toHaveBeenCalledTimes(1);
    handles.setCurrentSession(signedIn({ serverUrl: "https://other.example" }));
    await clientOptions().setTokens({
      access_token: "a3",
      refresh_token: "r3",
    });
    expect(handles.values.session?.accessToken).toBe("access");
    expect(SecureStore.setItemAsync).toHaveBeenCalledTimes(1);
  });

  it("takes over a new session's tokens for the current sign-in only", async () => {
    const { handles, auth } = setup();
    const session = signedIn();
    handles.setCurrentSession(session);
    const client = auth.makeClient(session, 0);
    const notify = jest.spyOn(client.api, "notifyTokensChanged");
    const tokens = { access_token: "a2", refresh_token: "r2" };
    await auth.replaceTokens(client, tokens, 1);
    expect(handles.values.session?.accessToken).toBe("access");
    expect(notify).not.toHaveBeenCalled();
    await auth.replaceTokens(client, tokens, 0);
    expect(handles.values.session).toMatchObject({
      accessToken: "a2",
      refreshToken: "r2",
    });
    expect(SecureStore.setItemAsync).toHaveBeenCalledTimes(1);
    expect(notify).toHaveBeenCalledTimes(1);
  });

  it("expires the sign-in when the server rejects its refresh, unless it is over", async () => {
    const { handles, auth } = setup();
    const session = signedIn();
    handles.setCurrentSession(session);
    auth.makeClient(session, 0);
    const { onAuthenticationExpired } = clientOptions();
    handles.generationRef.current = 5;
    onAuthenticationExpired();
    expect(handles.values.sessionExpired).toBe(false);
    handles.generationRef.current = 0;
    onAuthenticationExpired();
    await Promise.resolve();
    expect(handles.values).toMatchObject({
      sessionExpired: true,
      error: "Your session expired. Sign in again.",
      session: null,
    });
  });
});

describe("readProfile", () => {
  it("takes the profile over, keeps a listed organization and saves it for offline use", async () => {
    const { handles, auth } = setup();
    handles.setCurrentSession(
      withoutUser(signedIn({ organizationId: "org-b" })),
    );
    await auth.readProfile(profileClient(), 0);
    expect(handles.values).toMatchObject({
      user: profile,
      organizations: [orgA, orgB],
      offline: false,
      session: { organizationId: "org-b", userId: 7 },
    });
    expect(mockStore.account).toHaveBeenCalledWith(
      "https://curia.example/api/v1|org-b|7",
    );
    expect(mockSaved.saveProfile).toHaveBeenCalledWith(profile, [orgA, orgB]);
    expect(SecureStore.setItemAsync).toHaveBeenCalledTimes(1);
  });

  it("opens the first organization when the saved one is gone", async () => {
    const { handles, auth } = setup();
    handles.setCurrentSession(signedIn({ organizationId: "org-gone" }));
    await auth.readProfile(profileClient(), 0);
    expect(handles.values.session?.organizationId).toBe("org-a");
    handles.setCurrentSession(signedIn());
    const client = profileClient();
    mocksOf(client).me.mockResolvedValueOnce({ ...profile, organizations: [] });
    await auth.readProfile(client, 0);
    expect(handles.values.session?.organizationId).toBeNull();
  });

  it("refreshes an expired access token once and reads the profile again", async () => {
    const { handles, auth } = setup();
    handles.setCurrentSession(signedIn());
    const client = profileClient();
    mocksOf(client).me.mockRejectedValueOnce(unauthorized());
    await auth.readProfile(client, 0);
    expect(mocksOf(client).refresh).toHaveBeenCalledTimes(1);
    expect(handles.values.user).toBe(profile);
  });

  it("keeps a sign-in it could not verify retryable", async () => {
    const { handles, auth } = setup();
    handles.setCurrentSession(signedIn());
    const noRefresh = profileClient();
    mocksOf(noRefresh).me.mockRejectedValueOnce(unauthorized());
    mocksOf(noRefresh).refresh.mockResolvedValueOnce(false);
    await expect(auth.readProfile(noRefresh, 0)).rejects.toThrow(
      "Could not verify your saved session.",
    );
    const rejected = profileClient();
    mocksOf(rejected)
      .me.mockRejectedValueOnce(unauthorized())
      .mockRejectedValueOnce(unauthorized());
    await expect(auth.readProfile(rejected, 0)).rejects.toMatchObject({
      status: 401,
    });
    const offline = profileClient();
    mocksOf(offline).me.mockRejectedValueOnce(new ConnectionError());
    await expect(auth.readProfile(offline, 0)).rejects.toThrow(ConnectionError);
    expect(mocksOf(offline).refresh).not.toHaveBeenCalled();
    expect(handles.values.user).toBeNull();
  });

  it("drops the profile of a sign-in that ended meanwhile", async () => {
    const { handles, auth } = setup();
    handles.setCurrentSession(signedIn());
    const client = profileClient();
    mocksOf(client).me.mockImplementationOnce(() => {
      handles.generationRef.current += 1;
      return Promise.resolve(profile);
    });
    await auth.readProfile(client, 0);
    expect(handles.values.user).toBeNull();
  });
});

describe("openOffline", () => {
  it("shows the profile saved for the account", async () => {
    const { handles, auth } = setup();
    mockSaved.loadProfile.mockResolvedValue({
      user: profile,
      organizations: [orgA],
    });
    handles.setError("Could not reach this OpenCuria server.");
    expect(await auth.openOffline(signedIn(), 0)).toBe(true);
    expect(mockStore.account).toHaveBeenCalledWith(SCOPE);
    expect(handles.values).toMatchObject({
      user: profile,
      organizations: [orgA],
      error: null,
      offline: true,
    });
  });

  it("has nothing to show without an account, a saved profile or a valid server", async () => {
    const { auth } = setup();
    expect(await auth.openOffline(withoutUser(signedIn()), 0)).toBe(false);
    expect(await auth.openOffline(signedIn({ serverUrl: "ftp://x" }), 0)).toBe(
      false,
    );
    mockSaved.loadProfile.mockResolvedValueOnce(null);
    expect(await auth.openOffline(signedIn(), 0)).toBe(false);
    mockSaved.loadProfile.mockRejectedValueOnce(new Error("corrupt"));
    expect(await auth.openOffline(signedIn(), 0)).toBe(false);
  });

  it("stays online when the server answered while the saved profile loaded", async () => {
    const { handles, auth } = setup();
    handles.setCurrentSession(signedIn());
    let finish: (value: unknown) => void = () => undefined;
    mockSaved.loadProfile.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const opening = auth.openOffline(signedIn(), 0);
    await auth.readProfile(profileClient(), 0);
    finish({ user: { ...profile, first_name: "Old" }, organizations: [] });
    expect(await opening).toBe(false);
    expect(handles.values).toMatchObject({ user: profile, offline: false });
  });
});

describe("signing out", () => {
  it("resets to signed out and drops what was saved and shown", () => {
    const { handles, auth, disposeScope } = setup();
    handles.setCurrentSession(signedIn());
    handles.setUser(profile);
    handles.setOrganizations([orgA]);
    handles.setOffline(true);
    expect(auth.resetSignedOut("Signed out elsewhere", false)).toBe(1);
    expect(disposeScope).toHaveBeenCalledTimes(1);
    expect(handles.values).toMatchObject({
      session: null,
      user: null,
      organizations: [],
      offline: false,
      error: "Signed out elsewhere",
      sessionExpired: false,
      booting: false,
    });
    expect(mockStore.clear).toHaveBeenCalledTimes(1);
    expect(clearVoiceClips).toHaveBeenCalledTimes(1);
    expect(forgetAccounts).toHaveBeenCalledTimes(1);
  });

  it("reports a saved session it could not clear after expiry", async () => {
    const { handles, auth } = setup();
    jest
      .mocked(SecureStore.deleteItemAsync)
      .mockRejectedValueOnce(new Error("Keychain locked"));
    await auth.expireAuthentication();
    expect(handles.values).toMatchObject({
      sessionExpired: true,
      error: "Keychain locked",
    });
  });

  it("does not store a session once a newer one replaced it", async () => {
    const { handles, auth } = setup();
    const old = signedIn();
    handles.setCurrentSession(signedIn({ accessToken: "newer" }));
    await auth.saveSession(old, 0);
    expect(SecureStore.setItemAsync).not.toHaveBeenCalled();
  });
});

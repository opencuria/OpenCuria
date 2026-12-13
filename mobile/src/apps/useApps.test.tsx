import { act, renderHook, waitFor } from "@testing-library/react-native";
import type { AppManifest, PublishedApp } from "@opencuria/client/types/apps";
import type { InstallOptions, InstalledApp } from "./appInstaller";
import { appRows } from "./appPresentation";
import type { AppLaunchRequest } from "./appRuntime";
import {
  openApp,
  runPrimaryAction,
  useApps,
  type AppsClient,
  type AppsInstaller,
  type AppsState,
} from "./useApps";
import {
  OTHER_SCOPE,
  SCOPE,
  appRuntimeCalls,
  installed,
  published,
} from "./apps.fixtures";

type AppsFixtures = typeof import("./apps.fixtures");
jest.mock("./appRuntime", () =>
  jest.requireActual<AppsFixtures>("./apps.fixtures").appRuntimeStandIn(),
);
const mockOpenInstalledApp = appRuntimeCalls.open;
const mockClearData = appRuntimeCalls.clear;

const mockToasts: { title: string; tone?: string }[] = [];
jest.mock("../ui/toast", () => ({
  showToast: (toast: { title: string; tone?: string }) =>
    mockToasts.push(toast),
}));

beforeEach(() => {
  mockToasts.length = 0;
  mockClearData.mockClear();
  mockOpenInstalledApp.mockClear();
});
afterEach(() => jest.restoreAllMocks());

/** What the installer hands the runtime to open `copy`. */
function launchOf(copy: InstalledApp): AppLaunchRequest {
  return {
    appId: copy.appId,
    versionId: copy.versionId,
    name: copy.name,
    manifest: {},
    localAssets: {},
    orientation: "default",
  };
}

describe("useApps", () => {
  const bundle = { md5: "md5-1", sha256: "sha-1", size: 2 };
  const manifest: AppManifest = {
    app_id: "game",
    version_id: "game-v1",
    number: 1,
    name: "Game",
    slug: "game",
    version_name: "1.1.0",
    sdk_version: "57.0.0",
    platform: "android",
    expo_config: {},
    bundle,
    assets: [],
    icon: null,
    created_at: "2026-11-01T00:00:00Z",
  };

  function client(apps: PublishedApp[]) {
    /** The realtime events the hook listens to, with their listeners. */
    const listeners: { event: string; callback: (data: never) => void }[] = [];
    return {
      listeners,
      apps: {
        list: jest.fn(() => Promise.resolve(apps)),
        manifest: jest.fn(() => Promise.resolve(manifest)),
        fileRequest: jest.fn((app: string, version: string, sha: string) => ({
          url: `https://curia.test/apps/${app}/${version}/${sha}`,
          headers: {},
        })),
        delete: jest.fn(() => Promise.resolve(undefined)),
        gatewaySession: jest.fn((app: string) =>
          Promise.resolve({
            url: `https://curia.test/ws/app-backends/${app}`,
            token: "app-session",
            expires_at: "2026-11-07T12:00:00Z",
            domain: "opencuria.local",
          }),
        ),
      },
      realtime: {
        on: (event: string, callback: (data: never) => void) => {
          listeners.push({ event, callback });
          return () => undefined;
        },
        onReconnect: () => () => undefined,
      },
    } satisfies AppsClient & { listeners: unknown };
  }

  function installer(copies: InstalledApp[] = []) {
    const local = [...copies];
    return {
      installed: jest.fn(() => Promise.resolve([...local])),
      install: jest.fn((_manifest: AppManifest, options: InstallOptions) => {
        options.fileRequest("sha-1");
        options.onProgress?.({ done: 1, total: 2 });
        const copy = installed("game", "Game");
        local.push(copy);
        return Promise.resolve(copy);
      }),
      uninstall: jest.fn((appId: string) => {
        local.splice(
          local.findIndex((copy) => copy.appId === appId),
          1,
        );
        return Promise.resolve();
      }),
      launchRequest: jest.fn((copy: InstalledApp) =>
        Promise.resolve(launchOf(copy)),
      ),
      iconUri: () => null,
      markOpened: jest.fn(() => Promise.resolve()),
    } satisfies AppsInstaller;
  }

  it("installs, opens and removes apps through the installer and runtime", async () => {
    const api = client([published("game", "Game")]);
    const local = installer();
    const { result } = renderHook(() => useApps(api, SCOPE, local));
    await waitFor(() => {
      expect(result.current.loaded).toBe(true);
    });
    expect(result.current.rows[0]?.state).toBe("available");

    await act(async () => {
      expect(await result.current.install("game")).toBe(true);
    });
    expect(api.apps.manifest).toHaveBeenCalledWith(
      "game",
      "game-v1",
      expect.stringMatching(/^(android|ios)$/),
    );
    expect(api.apps.fileRequest).toHaveBeenCalledWith(
      "game",
      "game-v1",
      "sha-1",
    );
    expect(local.install).toHaveBeenCalledWith(
      manifest,
      expect.objectContaining({ scope: SCOPE }),
    );
    expect(result.current.rows[0]?.state).toBe("installed");
    expect(result.current.progress).toEqual({});

    await act(async () => result.current.open("game"));
    expect(api.apps.gatewaySession).toHaveBeenCalledWith("game");
    expect(mockOpenInstalledApp).toHaveBeenCalledWith({
      ...launchOf(installed("game", "Game")),
      gateway: {
        url: "https://curia.test/ws/app-backends/game",
        token: "app-session",
        domain: "opencuria.local",
      },
    });

    await act(async () => result.current.uninstall("game"));
    expect(local.uninstall).toHaveBeenCalledWith("game");
    expect(mockClearData).toHaveBeenCalledWith("game");
    expect(result.current.rows[0]?.state).toBe("available");
  });

  it("ignores a second tap while an install or open is running", async () => {
    const api = client([published("game", "Game")]);
    const local = installer();
    const { result } = renderHook(() => useApps(api, SCOPE, local));
    await waitFor(() => {
      expect(result.current.loaded).toBe(true);
    });

    await act(async () => {
      const results = await Promise.all([
        result.current.install("game"),
        result.current.install("game"),
      ]);
      expect(results).toEqual([true, false]);
    });
    await act(async () => {
      await Promise.all([
        result.current.open("game"),
        result.current.open("game"),
      ]);
    });

    expect(local.install).toHaveBeenCalledTimes(1);
    expect(local.launchRequest).toHaveBeenCalledTimes(1);
    // Once finished, the app can be opened again.
    await act(async () => result.current.open("game"));
    expect(local.launchRequest).toHaveBeenCalledTimes(2);
  });

  it("opens installed apps without a backend route when offline", async () => {
    const api = client([]);
    api.apps.gatewaySession.mockRejectedValueOnce(new Error("offline"));
    const local = installer([installed("game", "Game")]);
    const { result } = renderHook(() => useApps(api, SCOPE, local));
    await waitFor(() => {
      expect(result.current.rows).toHaveLength(1);
    });

    await act(async () => result.current.open("game"));

    expect(mockOpenInstalledApp).toHaveBeenLastCalledWith(
      launchOf(installed("game", "Game")),
    );
  });

  it("opens and removes other accounts' apps without asking this server", async () => {
    const api = client([]);
    const local = installer([
      { ...installed("chess", "Chess"), scope: OTHER_SCOPE },
    ]);
    const { result } = renderHook(() => useApps(api, SCOPE, local));
    await waitFor(() => {
      expect(result.current.loaded).toBe(true);
    });
    expect(result.current.rows[0]).toMatchObject({
      appId: "chess",
      state: "installed",
      otherAccount: "other.example",
    });

    await act(async () => result.current.open("chess"));
    expect(api.apps.gatewaySession).not.toHaveBeenCalled();
    expect(mockOpenInstalledApp).toHaveBeenLastCalledWith(
      launchOf({ ...installed("chess", "Chess"), scope: OTHER_SCOPE }),
    );

    // Gone for good: only signing in to its server lists it again.
    await act(async () => result.current.uninstall("chess"));
    expect(local.uninstall).toHaveBeenCalledWith("chess");
    expect(mockClearData).toHaveBeenCalledWith("chess");
    expect(result.current.rows).toEqual([]);
    await act(async () => {
      expect(await result.current.install("chess")).toBe(false);
    });
  });

  it("reports a failed install and keeps the app available", async () => {
    const api = client([published("game", "Game")]);
    api.apps.manifest.mockRejectedValueOnce(new Error("offline"));
    const local = installer();
    const { result } = renderHook(() => useApps(api, SCOPE, local));
    await waitFor(() => {
      expect(result.current.loaded).toBe(true);
    });
    await act(async () => {
      expect(await result.current.install("game")).toBe(false);
    });
    expect(result.current.rows[0]?.state).toBe("available");
    expect(result.current.progress).toEqual({});
  });
  it("refreshes the list once the events of a run settle", async () => {
    jest.useFakeTimers({ doNotFake: ["queueMicrotask", "nextTick"] });
    const api = client([published("game", "Game")]);
    const local = installer();
    renderHook(() => useApps(api, SCOPE, local));
    await act(() => Promise.resolve());
    expect(api.apps.list).toHaveBeenCalledTimes(1);
    expect(api.listeners.map(({ event }) => event)).toEqual([
      "harness.session_status",
    ]);
    const [{ callback: settle } = { callback: () => undefined }] =
      api.listeners;
    act(() => {
      Reflect.apply(settle, undefined, []);
      jest.advanceTimersByTime(400);
      Reflect.apply(settle, undefined, []);
      jest.advanceTimersByTime(400);
    });
    expect(api.apps.list).toHaveBeenCalledTimes(1);
    await act(async () => {
      jest.advanceTimersByTime(200);
      await Promise.resolve();
    });
    expect(api.apps.list).toHaveBeenCalledTimes(2);
    jest.useRealTimers();
  });

  it("asks the server nothing while offline and lists installed apps", async () => {
    const api = client([published("chess", "Chess")]);
    const local = installer([installed("game", "Game")]);
    const { result } = renderHook(() =>
      useApps(api, SCOPE, local, { offline: true }),
    );
    await waitFor(() => {
      expect(result.current.rows.map(({ appId }) => appId)).toEqual(["game"]);
    });
    expect(api.apps.list).not.toHaveBeenCalled();
    expect(result.current.offline).toBe(true);
  });

  it("deletes an app from the server, an installed copy stays", async () => {
    const api = client([published("game", "Game"), published("tip", "Tip")]);
    const local = installer([installed("game", "Game")]);
    const { result } = renderHook(() => useApps(api, SCOPE, local));
    await waitFor(() => {
      expect(result.current.rows).toHaveLength(2);
    });
    await act(() => result.current.remove("tip"));
    expect(api.apps.delete).toHaveBeenCalledWith("tip");
    expect(result.current.rows.map(({ appId }) => appId)).toEqual(["game"]);
    expect(mockToasts).toEqual([{ title: "Tip deleted", tone: "success" }]);
    api.apps.delete.mockRejectedValueOnce(new Error("offline"));
    await act(() => result.current.remove("game"));
    expect(mockToasts.at(-1)).toMatchObject({
      title: "Could not delete the app",
      tone: "error",
    });
    expect(result.current.rows[0]?.state).toBe("installed");
  });

  it("reports a removal that failed", async () => {
    const local = installer([installed("game", "Game")]);
    local.uninstall.mockRejectedValueOnce(new Error("busy"));
    const api = client([]);
    const { result } = renderHook(() => useApps(api, SCOPE, local));
    await waitFor(() => {
      expect(result.current.rows).toHaveLength(1);
    });
    await act(() => result.current.uninstall("game"));
    expect(mockToasts).toEqual([
      expect.objectContaining({ title: "Could not remove the app" }),
    ]);
    expect(mockClearData).not.toHaveBeenCalled();
  });

  it("opens only a copy installed for the account and reports one that fails", async () => {
    const local = installer([installed("game", "Game")]);
    await expect(openApp(null, SCOPE, "chess", local)).resolves.toBe(false);
    await expect(openApp(null, OTHER_SCOPE, "game", local)).resolves.toBe(
      false,
    );
    await expect(openApp(null, SCOPE, "game", local)).resolves.toBe(true);
    expect(local.markOpened).toHaveBeenCalledWith("game");
    mockOpenInstalledApp.mockRejectedValueOnce(new Error(""));
    await expect(openApp(null, SCOPE, "game", local)).resolves.toBe(true);
    expect(mockToasts).toEqual([
      expect.objectContaining({ title: "Could not open Game", tone: "error" }),
    ]);
  });
});

describe("runPrimaryAction", () => {
  const rows = appRows(
    [
      published("todo", "Todo"),
      published("tip", "Tip", 2),
      published("game", "Game"),
    ],
    [installed("todo", "Todo"), installed("tip", "Tip", 1)],
    { scope: SCOPE, platform: "android", hostSdk: 57 },
  );
  const row = (appId: string) => {
    const found = rows.find((item) => item.appId === appId);
    if (!found) throw new Error(`No row ${appId}.`);
    return found;
  };
  function apps(installs = true) {
    const calls: string[] = [];
    const state: Pick<AppsState, "install" | "open"> = {
      install: (appId) => {
        calls.push(`install ${appId}`);
        return Promise.resolve(installs);
      },
      open: (appId) => {
        calls.push(`open ${appId}`);
        return Promise.resolve();
      },
    };
    return { state, calls };
  }

  it("opens an installed app, updates an outdated one first and installs a new one", async () => {
    const { state, calls } = apps();
    await runPrimaryAction(state, row("todo"));
    await runPrimaryAction(state, row("tip"));
    await runPrimaryAction(state, row("game"));
    expect(calls).toEqual([
      "open todo",
      "install tip",
      "open tip",
      "install game",
    ]);
  });

  it("does not open an app whose update failed", async () => {
    const { state, calls } = apps(false);
    await runPrimaryAction(state, row("tip"));
    expect(calls).toEqual(["install tip"]);
  });

  it("does nothing for an app this device cannot run", async () => {
    const { state, calls } = apps();
    await runPrimaryAction(state, { ...row("game"), state: "unsupported" });
    expect(calls).toEqual([]);
  });
});

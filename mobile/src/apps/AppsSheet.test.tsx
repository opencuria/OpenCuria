import { Alert, type AlertButton } from "react-native";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react-native";
import type { AppManifest, PublishedApp } from "@opencuria/client/types/apps";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { ThemeProvider } from "../ui/theme";
import type {
  AppInstaller,
  InstallOptions,
  InstalledApp,
} from "./appInstaller";
import { appRows } from "./appPresentation";
import { appScope } from "../state/session/accountScope";
import { AppsSheet } from "./AppsSheet";
import { useApps, type AppsState } from "./useApps";
import { present } from "../platform/expectations.fixtures";
import { actAsync } from "../ui/testing.fixtures";

const mockOpenInstalledApp = jest.fn<Promise<void>, [unknown]>(() =>
  Promise.resolve(),
);
const mockClearData = jest.fn<Promise<void>, [string]>(() => Promise.resolve());
jest.mock("./appRuntime", () => ({
  isAppRuntimeAvailable: () => true,
  openInstalledApp: (request: unknown) => mockOpenInstalledApp(request),
  clearAppRuntimeData: (appId: string) => mockClearData(appId),
}));
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const SCOPE = appScope("https://curia.test", "org", 7);
const OTHER_SCOPE = appScope("https://other.example/api/v1", "org", 3);

/** Alert stand-in that presses the destructive button. */
function confirmDestructive(
  _title: string,
  _message?: string,
  buttons?: AlertButton[],
): void {
  buttons?.find((button) => button.style === "destructive")?.onPress?.();
}

function published(id: string, name: string, number = 1): PublishedApp {
  return {
    id,
    name,
    slug: name.toLowerCase(),
    workspace_id: "ws",
    workspace_name: "dev",
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-01T00:00:00Z",
    latest_version: {
      id: `${id}-v${String(number)}`,
      number,
      version_name: `1.${String(number)}.0`,
      sdk_version: "57.0.0",
      notes: "",
      created_at: "2026-11-01T00:00:00Z",
      icon_sha256: null,
      platforms: { android: 2_000_000, ios: 2_000_000 },
    },
  };
}

function installed(appId: string, name: string, number = 1): InstalledApp {
  return {
    appId,
    scope: SCOPE,
    name,
    slug: name.toLowerCase(),
    versionId: `${appId}-v${String(number)}`,
    versionNumber: number,
    versionName: `1.${String(number)}.0`,
    sdkVersion: "57.0.0",
    publishedAt: "2026-10-01T00:00:00Z",
    installedAt: "2026-10-02T00:00:00Z",
    updatedAt: "2026-10-02T00:00:00Z",
    hasIcon: false,
  };
}

function state(
  overrides: Partial<AppsState> = {},
  rows = appRows(
    [
      published("todo", "Todo"),
      published("tip", "Tip", 2),
      published("game", "Game"),
    ],
    [installed("todo", "Todo"), installed("tip", "Tip", 1)],
    { scope: SCOPE, platform: "android", hostSdk: 57 },
  ),
): AppsState {
  return {
    rows,
    loaded: true,
    loading: false,
    error: null,
    progress: {},
    supported: true,
    offline: false,
    platform: "android",
    refresh: jest.fn(() => Promise.resolve()),
    install: jest.fn(() => Promise.resolve(true)),
    open: jest.fn(() => Promise.resolve()),
    uninstall: jest.fn(() => Promise.resolve()),
    remove: jest.fn(() => Promise.resolve()),
    icons: {},
    ...overrides,
  };
}

function renderSheet(apps: AppsState) {
  return render(
    <ThemeProvider initialMode="light">
      <AppsSheet visible onClose={jest.fn()} apps={apps} />
    </ThemeProvider>,
  );
}

afterEach(() => jest.restoreAllMocks());

describe("AppsSheet", () => {
  it("groups installed apps and apps to install with their next step", async () => {
    const apps = state();
    renderSheet(apps);
    expect(apps.refresh).toHaveBeenCalled();
    expect(screen.getByText("Installed")).toBeTruthy();
    expect(screen.getByText("Ready to install")).toBeTruthy();
    expect(screen.getByText("Version 1.1.0 → 1.2.0")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Update Tip" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Install Game" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Open Todo" })).toBeTruthy();

    await actAsync(() => {
      fireEvent.press(
        screen.getByRole("button", { name: "Todo, Version 1.1.0" }),
      );
    });
    expect(apps.open).toHaveBeenCalledWith("todo");

    await actAsync(() => {
      fireEvent.press(
        screen.getByRole("button", { name: "Game, Version 1.1.0 · 1.9 MB" }),
      );
    });
    expect(apps.install).toHaveBeenCalledWith("game");
    expect(apps.open).not.toHaveBeenCalledWith("game");
  });

  it("updates an outdated app before opening it", async () => {
    const apps = state();
    renderSheet(apps);
    await actAsync(() => {
      fireEvent.press(
        screen.getByRole("button", { name: "Tip, Version 1.1.0 → 1.2.0" }),
      );
    });
    expect(apps.install).toHaveBeenCalledWith("tip");
    expect(apps.open).toHaveBeenCalledWith("tip");
  });

  it("offers no action for apps this device cannot run", () => {
    renderSheet(
      state(
        {},
        appRows(
          [
            published("todo", "Todo"),
            {
              ...published("future", "Future"),
              latest_version: {
                ...present(published("future", "Future").latest_version),
                sdk_version: "58.0.0",
              },
            },
          ],
          [],
          { scope: SCOPE, platform: "android", hostSdk: 57 },
        ),
      ),
    );
    expect(screen.getByTestId("app-action-todo")).toBeTruthy();
    expect(screen.queryByTestId("app-action-future")).toBeNull();
    expect(
      screen.getByRole("button", { name: /^Future, Needs Expo SDK 58/ }),
    ).toBeDisabled();
  });

  it("confirms before removing an app from the device", () => {
    const alert = jest
      .spyOn(Alert, "alert")
      .mockImplementation(confirmDestructive);
    const apps = state();
    renderSheet(apps);
    fireEvent.press(screen.getByRole("button", { name: "Actions for Todo" }));
    fireEvent.press(screen.getByText("Remove from device"));
    expect(alert).toHaveBeenCalledWith(
      "Remove Todo?",
      "The app and its data leave this device.",
      expect.any(Array),
    );
    expect(apps.uninstall).toHaveBeenCalledWith("todo");
  });

  it("lists other accounts' apps apart, to open or remove only", async () => {
    const alert = jest
      .spyOn(Alert, "alert")
      .mockImplementation(confirmDestructive);
    const apps = state(
      {},
      appRows(
        [published("todo", "Todo")],
        [
          installed("todo", "Todo"),
          { ...installed("chess", "Chess"), scope: OTHER_SCOPE },
        ],
        { scope: SCOPE, platform: "android", hostSdk: 57 },
      ),
    );
    renderSheet(apps);
    expect(screen.getByText("Other accounts")).toBeTruthy();
    expect(
      screen.getByText(/Installed while signed in elsewhere/),
    ).toBeTruthy();
    expect(screen.getByText("other.example")).toBeTruthy();

    await actAsync(() => {
      fireEvent.press(screen.getByRole("button", { name: "Open Chess" }));
    });
    expect(apps.open).toHaveBeenCalledWith("chess");

    fireEvent.press(screen.getByRole("button", { name: "Actions for Chess" }));
    expect(screen.queryByText("Delete app")).toBeNull();
    expect(screen.queryByText("Install")).toBeNull();
    fireEvent.press(screen.getByText("Remove from device"));
    expect(alert).toHaveBeenCalledWith(
      "Remove Chess?",
      "The app and its data leave this device. To install it again, sign in to its account on other.example.",
      expect.any(Array),
    );
    expect(apps.uninstall).toHaveBeenCalledWith("chess");
  });

  it("lists installed apps without waiting for the server while offline", () => {
    const apps = state(
      { offline: true, loaded: false },
      appRows([], [installed("todo", "Todo")], {
        scope: SCOPE,
        platform: "android",
        hostSdk: 57,
      }),
    );
    renderSheet(apps);
    expect(
      screen.getByText(/You’re offline\. Installed apps still open/),
    ).toBeTruthy();
    expect(screen.queryByText("Loading")).toBeNull();
    expect(screen.queryByText("Retry")).toBeNull();
    expect(screen.getByText("Todo")).toBeTruthy();
  });

  it("offers a retry when apps could not load and none are installed", async () => {
    const apps = state({ loaded: false, error: "Network request failed" }, []);
    renderSheet(apps);
    expect(screen.getByText("Couldn’t load apps")).toBeTruthy();
    expect(screen.getByText("Network request failed")).toBeTruthy();
    expect(apps.refresh).toHaveBeenCalledTimes(1);
    await actAsync(() => {
      fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    });
    expect(apps.refresh).toHaveBeenCalledTimes(2);
  });
});

describe("useApps", () => {
  const manifest = { app_id: "game", version_id: "game-v1" } as AppManifest;

  function client(apps: PublishedApp[]) {
    return {
      api: { baseUrl: "https://curia.test" },
      apps: {
        list: jest.fn(() => Promise.resolve(apps)),
        manifest: jest.fn(() => Promise.resolve(manifest)),
        fileRequest: jest.fn((app: string, version: string, sha: string) => ({
          url: `https://curia.test/apps/${app}/${version}/${sha}`,
          headers: {},
        })),
        delete: jest.fn(() => Promise.resolve()),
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
        on: jest.fn(() => () => undefined),
        onReconnect: jest.fn(() => () => undefined),
      },
    };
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
        Promise.resolve({
          appId: copy.appId,
        }),
      ),
      iconUri: () => null,
    };
  }

  it("installs, opens and removes apps through the installer and runtime", async () => {
    const api = client([published("game", "Game")]);
    const local = installer();
    const { result } = renderHook(() =>
      useApps(
        api as unknown as OpenCuriaClient,
        SCOPE,
        local as unknown as AppInstaller,
      ),
    );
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
      appId: "game",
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
    const { result } = renderHook(() =>
      useApps(
        api as unknown as OpenCuriaClient,
        SCOPE,
        local as unknown as AppInstaller,
      ),
    );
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
    const { result } = renderHook(() =>
      useApps(
        api as unknown as OpenCuriaClient,
        SCOPE,
        local as unknown as AppInstaller,
      ),
    );
    await waitFor(() => {
      expect(result.current.rows).toHaveLength(1);
    });

    await act(async () => result.current.open("game"));

    expect(mockOpenInstalledApp).toHaveBeenLastCalledWith({ appId: "game" });
  });

  it("opens and removes other accounts' apps without asking this server", async () => {
    const api = client([]);
    const local = installer([
      { ...installed("chess", "Chess"), scope: OTHER_SCOPE },
    ]);
    const { result } = renderHook(() =>
      useApps(
        api as unknown as OpenCuriaClient,
        SCOPE,
        local as unknown as AppInstaller,
      ),
    );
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
    expect(mockOpenInstalledApp).toHaveBeenLastCalledWith({ appId: "chess" });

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
    const { result } = renderHook(() =>
      useApps(
        api as unknown as OpenCuriaClient,
        SCOPE,
        local as unknown as AppInstaller,
      ),
    );
    await waitFor(() => {
      expect(result.current.loaded).toBe(true);
    });
    await act(async () => {
      expect(await result.current.install("game")).toBe(false);
    });
    expect(result.current.rows[0]?.state).toBe("available");
    expect(result.current.progress).toEqual({});
  });
});

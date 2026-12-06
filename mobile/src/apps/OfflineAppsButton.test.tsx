import { fireEvent, render, screen } from "@testing-library/react-native";
import type { NativeAuthSession } from "../platform/storage";
import { ThemeProvider } from "../ui/theme";
import type { InstalledApp } from "./appInstaller";
import { appRows } from "./appPresentation";
import { appScope } from "../state/session/accountScope";
import { OfflineAppsButton } from "./OfflineAppsButton";
import type { AppsState } from "./useApps";

const mockUseApps = jest.fn<AppsState, unknown[]>();
jest.mock("./useApps", () => ({
  ...jest.requireActual<typeof import("./useApps")>("./useApps"),
  useApps: (...args: unknown[]) => mockUseApps(...args),
}));
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const SCOPE = appScope("https://curia.test", "org", 7);
const client = {
  api: { baseUrl: "https://curia.test" },
  apps: {
    list: jest.fn(),
    manifest: jest.fn(),
    fileRequest: jest.fn(),
    delete: jest.fn(),
    gatewaySession: jest.fn(),
  },
  realtime: { on: jest.fn(), onReconnect: jest.fn() },
};
const session: NativeAuthSession = {
  accessToken: "a",
  refreshToken: "r",
  serverUrl: "https://curia.test",
  organizationId: "org",
  userId: 7,
};

function copy(scope = SCOPE): InstalledApp {
  return {
    appId: "game",
    scope,
    name: "Game",
    slug: "game",
    versionId: "game-v1",
    versionNumber: 1,
    versionName: "1.0.0",
    sdkVersion: "57.0.0",
    publishedAt: "2026-10-01T00:00:00Z",
    installedAt: "2026-10-02T00:00:00Z",
    updatedAt: "2026-10-02T00:00:00Z",
    hasIcon: false,
  };
}

function apps(installed: InstalledApp[]): AppsState {
  return {
    rows: appRows([], installed, {
      scope: SCOPE,
      platform: "android",
      hostSdk: 57,
    }),
    loaded: false,
    loading: false,
    error: "Check your connection and try again.",
    progress: {},
    supported: true,
    offline: false,
    platform: "android",
    refresh: jest.fn(() => Promise.resolve()),
    install: jest.fn(() => Promise.resolve(false)),
    open: jest.fn(() => Promise.resolve()),
    uninstall: jest.fn(() => Promise.resolve()),
    remove: jest.fn(() => Promise.resolve()),
    icons: {},
  };
}

function renderButton(value: NativeAuthSession = session) {
  return render(
    <ThemeProvider initialMode="light">
      <OfflineAppsButton client={client} session={value} />
    </ThemeProvider>,
  );
}

describe("OfflineAppsButton", () => {
  it("opens installed apps of the saved account while the server is offline", () => {
    const state = apps([copy()]);
    mockUseApps.mockReturnValue(state);
    renderButton();

    expect(mockUseApps).toHaveBeenCalledWith(client, SCOPE);
    fireEvent.press(screen.getByTestId("session-apps"));
    fireEvent.press(screen.getByText("Game"));

    expect(state.open).toHaveBeenCalledWith("game");
  });

  it("stays hidden without installed apps or a known account", () => {
    mockUseApps.mockReturnValue(apps([]));
    renderButton();
    expect(screen.queryByTestId("session-apps")).toBeNull();

    mockUseApps.mockReturnValue(apps([copy()]));
    const { accessToken, refreshToken, serverUrl, organizationId } = session;
    renderButton({ accessToken, refreshToken, serverUrl, organizationId });
    expect(screen.queryByTestId("session-apps")).toBeNull();
  });
});

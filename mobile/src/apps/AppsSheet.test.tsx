import { Alert, type AlertButton } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import { appRows } from "./appPresentation";
import { AppsSheet } from "./AppsSheet";
import type { AppsState } from "./useApps";
import { present } from "../platform/expectations.fixtures";
import { OTHER_SCOPE, SCOPE, installed, published } from "./apps.fixtures";
import { actAsync } from "../ui/testing.fixtures";

type AppsFixtures = typeof import("./apps.fixtures");
jest.mock("./appRuntime", () =>
  jest.requireActual<AppsFixtures>("./apps.fixtures").appRuntimeStandIn(),
);
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

/** Alert stand-in that presses the destructive button. */
function confirmDestructive(
  _title: string,
  _message?: string,
  buttons?: AlertButton[],
): void {
  buttons?.find((button) => button.style === "destructive")?.onPress?.();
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

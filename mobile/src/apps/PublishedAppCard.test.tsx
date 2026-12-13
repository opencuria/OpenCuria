import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import type { PublishedAppReference } from "@opencuria/chat-core/publishedApps";
import { ThemeProvider } from "../ui/theme";
import { appRows } from "./appPresentation";
import { SCOPE, appsState, installed, published } from "./apps.fixtures";
import { PublishedAppCard } from "./PublishedAppCard";
import type { AppsState } from "./useApps";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("expo-image", () => ({
  Image: (props: { accessibilityIgnoresInvertColors?: boolean }) => {
    const { View } = require("react-native") as typeof import("react-native");
    return <View testID="app-icon" {...props} />;
  },
}));

const reference = (appId: string): PublishedAppReference => ({
  appId,
  versionId: `${appId}-v1`,
  name: "Todo (sent)",
  version: 1,
  versionName: "1.1.0",
});

const apps = (overrides: Partial<AppsState> = {}) =>
  appsState(
    overrides,
    appRows(
      [published("todo", "Todo"), published("tip", "Tip", 2)],
      [installed("todo", "Todo"), installed("tip", "Tip", 1)],
      { scope: SCOPE, platform: "android", hostSdk: 57 },
    ),
  );
const card = (appId: string, state: AppsState) =>
  render(
    <ThemeProvider>
      <PublishedAppCard reference={reference(appId)} apps={state} />
    </ThemeProvider>,
  );

describe("PublishedAppCard", () => {
  it("opens an installed app with the device's name for it", () => {
    const state = apps({ icons: { todo: "file:///icons/todo.png" } });
    card("todo", state);
    expect(screen.getByText("Todo")).toBeTruthy();
    expect(screen.getByText("Version 1.1.0")).toBeTruthy();
    expect(screen.getByTestId("app-icon")).toHaveProp("source", {
      uri: "file:///icons/todo.png",
    });
    fireEvent.press(screen.getByRole("button", { name: "Open Todo" }));
    expect(state.open).toHaveBeenCalledWith("todo");
  });

  it("updates an outdated app before opening it", async () => {
    const state = apps();
    card("tip", state);
    fireEvent.press(screen.getByRole("button", { name: "Update Tip" }));
    await waitFor(() => {
      expect(state.open).toHaveBeenCalledWith("tip");
    });
    expect(state.install).toHaveBeenCalledWith("tip");
  });

  it("shows the download progress while it installs", () => {
    card("tip", apps({ progress: { tip: 0.42 } }));
    expect(screen.getByText("Downloading… 42%")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Update Tip" })).toBeBusy();
  });

  it("says when the app is no longer available, or which version was sent", () => {
    card("gone", apps());
    expect(screen.getByText("Todo (sent)")).toBeTruthy();
    expect(screen.getByText("No longer available")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
    card("gone", apps({ loaded: false, rows: [] }));
    expect(screen.getByText("Version 1.1.0")).toBeTruthy();
    // Installing from the card before the list knows it.
    card("gone", apps({ progress: { gone: 0.5 } }));
    expect(screen.getByText("Downloading… 50%")).toBeTruthy();
  });

  it("offers no action where apps cannot run", () => {
    card("todo", apps({ supported: false }));
    expect(screen.queryByRole("button", { name: "Open Todo" })).toBeNull();
  });
});

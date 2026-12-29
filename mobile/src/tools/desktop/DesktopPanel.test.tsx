import React from "react";
import { Dimensions, Platform, StyleSheet } from "react-native";
import { SafeAreaProvider } from "react-native-safe-area-context";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { DesktopPanel } from "./DesktopPanel";
import { actAsync, prop } from "../../ui/testing.fixtures";
import { fakeClient } from "./desktopClient.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("expo-crypto", () => ({
  randomUUID: () => "11111111-2222-4333-8444-555555555555",
}));
jest.mock("expo-clipboard", () => ({
  getStringAsync: jest.fn(() => Promise.resolve("from phone")),
  setStringAsync: jest.fn(() => Promise.resolve(true)),
}));

const mockToasts: unknown[] = [];
jest.mock("../../ui/toast", () => ({
  ...jest.requireActual<typeof import("../../ui/toast")>("../../ui/toast"),
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

const mockClearSharedCookies = jest.fn(() => Promise.resolve());
jest.mock("../../apps/appRuntime", () => ({
  clearSharedCookies: () => mockClearSharedCookies(),
}));

const mockInjected: string[] = [];
let mockPageMessage: ((data: string) => void) | null = null;
let mockPageLoads = 0;
let mockIncognito: boolean | undefined;
jest.mock("react-native-webview", () => {
  const { forwardRef, useEffect, useImperativeHandle } =
    jest.requireActual<typeof import("react")>("react");
  const { View } =
    jest.requireActual<typeof import("react-native")>("react-native");
  return {
    WebView: forwardRef(function MockWebView(
      props: {
        source: { uri: string };
        incognito?: boolean;
        onMessage: (event: unknown) => void;
      },
      ref: React.Ref<unknown>,
    ) {
      useImperativeHandle(ref, () => ({
        injectJavaScript: (script: string) => mockInjected.push(script),
      }));
      useEffect(() => {
        mockPageLoads += 1;
      }, []);
      mockIncognito = props.incognito;
      mockPageMessage = (data: string) => {
        props.onMessage({ nativeEvent: { data } });
      };
      return (
        <View testID="mock-webview" accessibilityHint={props.source.uri} />
      );
    }),
  };
});

async function flush() {
  for (let index = 0; index < 6; index += 1)
    await act(async () => {
      await Promise.resolve();
    });
}

/** The panel's area below its status bar, as laid out natively. */
function layoutBody(width: number, height: number) {
  fireEvent(screen.getByTestId("desktop-body"), "layout", {
    nativeEvent: { layout: { width, height } },
  });
}

const initialWindow = Dimensions.get("window");
const initialScreen = Dimensions.get("screen");
/** Turn the device: the window takes this size. */
function setWindow(width: number, height: number) {
  act(() => {
    Dimensions.set({ window: { ...initialWindow, width, height } });
  });
}

async function renderConnected({
  area = { width: 390, height: 700 },
  insets = { top: 0, left: 0, right: 0, bottom: 0 },
  onFullscreenChange,
  desktopControlRequested,
}: {
  area?: { width: number; height: number };
  insets?: { top: number; left: number; right: number; bottom: number };
  onFullscreenChange?: (fullscreen: boolean) => void;
  desktopControlRequested?: boolean;
} = {}) {
  const fake = fakeClient();
  render(
    <SafeAreaProvider
      initialMetrics={{ frame: { x: 0, y: 0, ...area }, insets }}
    >
      <ThemeProvider>
        <DesktopPanel
          client={fake.client}
          workspaceId="ws"
          workspaceName="demo"
          active
          media={null}
          bottomInset={0}
          onFullscreenChange={onFullscreenChange}
          desktopControlRequested={desktopControlRequested}
        />
      </ThemeProvider>
    </SafeAreaProvider>,
  );
  layoutBody(area.width, area.height);
  await flush();
  act(() => mockPageMessage?.('{"type":"state","state":"connected"}'));
  return fake;
}

beforeEach(() => {
  // Lease renewals and release grace periods must not outlive a test.
  jest.useFakeTimers({
    doNotFake: ["queueMicrotask", "nextTick", "setImmediate"],
  });
  mockInjected.length = 0;
  mockPageMessage = null;
  mockPageLoads = 0;
  mockIncognito = undefined;
  mockClearSharedCookies.mockClear();
  mockToasts.length = 0;
});

afterEach(() => {
  cleanup();
  jest.clearAllTimers();
  jest.useRealTimers();
  Dimensions.set({ window: initialWindow, screen: initialScreen });
});

it("starts the desktop when shown and loads the viewer once the lease is held", async () => {
  const fake = await renderConnected();
  expect(fake.desktop.start).toHaveBeenCalledWith(
    "ws",
    {
      viewer_client_id: "11111111-2222-4333-8444-555555555555",
      intent_revision: 1,
    },
    expect.anything(),
  );
  // The viewer page opens with a ticket issued for this workspace.
  expect(fake.desktop.viewerUrl).toHaveBeenCalledWith(
    "ws",
    "/ws/desktop/ws/",
    {
      viewer_client_id: "11111111-2222-4333-8444-555555555555",
      intent_revision: 1,
    },
    expect.anything(),
  );
  expect(prop(screen.getByTestId("mock-webview"), "accessibilityHint")).toBe(
    "https://curia.test/ws/desktop/ws/?intent_revision=1",
  );
  expect(screen.getByTestId("desktop-status")).toHaveTextContent("Connected");
  // The remote pointer is synced to the native cursor once connected.
  expect(mockInjected.at(-1)).toContain(".pointer(960,540,0,");
  expect(screen.getByTestId("desktop-show-keyboard")).toBeTruthy();
});

it("keeps the viewer's cookie from installed apps", async () => {
  await renderConnected();
  // iOS keeps it in the viewer's own data store; Android has one per process.
  expect(mockIncognito).toBe(Platform.OS === "ios");
  expect(mockClearSharedCookies).not.toHaveBeenCalled();
  // Closing the viewer clears the cookies apps share.
  screen.unmount();
  expect(mockClearSharedCookies).toHaveBeenCalledTimes(1);
});

it("sends typed text and backspaces from the hidden keyboard input", async () => {
  await renderConnected();
  const input = screen.getByTestId("desktop-keyboard-input", {
    includeHiddenElements: true,
  });
  mockInjected.length = 0;
  fireEvent.changeText(input, `${" ".repeat(16)}ls`);
  fireEvent.changeText(input, `${" ".repeat(16)}l`);
  expect(mockInjected).toEqual([
    expect.stringContaining('.text("ls",'),
    expect.stringContaining('.key({"key":"Backspace"'),
  ]);
  // Emptied input: the key press alone reports the backspace.
  fireEvent.changeText(input, "");
  mockInjected.length = 0;
  fireEvent(input, "keyPress", { nativeEvent: { key: "Backspace" } });
  expect(mockInjected).toEqual([expect.stringContaining('"Backspace"')]);
});

function startComputerUse(fake: ReturnType<typeof fakeClient>) {
  act(() =>
    fake.emit("harness.subtask_started", {
      workspace_id: "ws",
      subtask_id: "s",
      child_session_id: "c",
      agent: "ComputerUse",
    }),
  );
}

it("leaves the screen uncovered and read-only while Computer Use drives it, until the user takes control", async () => {
  const fake = await renderConnected();
  startComputerUse(fake);
  expect(screen.getByTestId("desktop-status")).toHaveTextContent(
    "Computer Use is in control",
  );
  // Nothing is laid over the screen; the action sits in the status bar.
  const remote = within(screen.getByTestId("desktop-screen"));
  expect(remote.queryByText(/Computer Use/)).toBeNull();
  expect(remote.queryByTestId("desktop-take-control")).toBeNull();
  expect(screen.queryByTestId("desktop-show-keyboard")).toBeNull();

  await actAsync(() => {
    fireEvent.press(screen.getByTestId("desktop-take-control"));
  });
  expect(fake.desktop.takeControl).toHaveBeenCalledWith(
    "ws",
    "11111111-2222-4333-8444-555555555555",
  );
  expect(screen.getByTestId("desktop-status")).toHaveTextContent(
    "You have control; agents wait",
  );
  expect(screen.getByTestId("desktop-show-keyboard")).toBeTruthy();

  await actAsync(() => {
    fireEvent.press(screen.getByTestId("desktop-release-control"));
  });
  expect(fake.desktop.releaseControl).toHaveBeenCalledWith(
    "ws",
    "11111111-2222-4333-8444-555555555555",
  );
  // Computer Use continues; the user may take control again.
  expect(screen.getByTestId("desktop-status")).toHaveTextContent(
    "Computer Use is in control",
  );
  expect(screen.getByTestId("desktop-take-control")).toBeTruthy();
  expect(screen.queryByTestId("desktop-show-keyboard")).toBeNull();
});

it("offers Take control when an agent asked for the desktop and names a failure", async () => {
  const fake = await renderConnected({ desktopControlRequested: true });
  expect(screen.getByTestId("desktop-status")).toHaveTextContent("Connected");
  fake.desktop.takeControl.mockRejectedValueOnce(new Error("Gone"));
  await actAsync(() => {
    fireEvent.press(screen.getByTestId("desktop-take-control"));
  });
  expect(mockToasts).toEqual([
    expect.objectContaining({ title: "Could not take control", tone: "error" }),
  ]);
  expect(screen.getByTestId("desktop-take-control")).toBeTruthy();
});

it("offers no control pill while nobody drives or asked for the desktop", async () => {
  await renderConnected();
  expect(screen.queryByTestId("desktop-take-control")).toBeNull();
  expect(screen.queryByTestId("desktop-release-control")).toBeNull();
});

it("pastes the phone clipboard and stops the desktop from the menu", async () => {
  const fake = await renderConnected();
  fireEvent.press(screen.getByTestId("desktop-menu"));
  mockInjected.length = 0;
  await actAsync(() => {
    fireEvent.press(screen.getByLabelText("Paste from clipboard"));
  });
  expect(fake.desktop.writeClipboard).toHaveBeenCalledWith("ws", "from phone");
  expect(mockInjected).toEqual([
    expect.stringContaining(
      '.key({"key":"v","code":"KeyV","keyCode":86},{"ctrl":true',
    ),
  ]);

  fireEvent.press(screen.getByTestId("desktop-menu"));
  await actAsync(() => {
    fireEvent.press(screen.getByLabelText("Stop desktop"));
  });
  await flush();
  expect(fake.desktop.stop).toHaveBeenCalledWith("ws", {
    viewer_client_id: "11111111-2222-4333-8444-555555555555",
    intent_revision: 1,
  });
  expect(screen.getByTestId("desktop-status")).toHaveTextContent("Stopped");
  expect(screen.getByTestId("desktop-stopped")).toBeTruthy();
});

it("fills a login from the menu with this viewer and closes the logins", async () => {
  const fake = await renderConnected();
  fireEvent.press(screen.getByTestId("desktop-menu"));
  await actAsync(() => {
    fireEvent.press(screen.getByLabelText("Logins"));
  });
  expect(fake.logins.desktop).toHaveBeenCalledWith("ws");
  expect(
    screen.getByTestId("desktop-logins-sheet", { includeHiddenElements: true }),
  ).toBeTruthy();
  await actAsync(() => {
    fireEvent.press(
      screen.getByTestId("website-login-fill:cred-1", {
        includeHiddenElements: true,
      }),
    );
  });
  expect(fake.logins.fillDesktop).toHaveBeenCalledWith("ws", {
    viewer_client_id: "11111111-2222-4333-8444-555555555555",
    origin: "https://example.com",
    credential_id: "cred-1",
  });
  expect(
    screen.queryByTestId("desktop-logins-sheet", {
      includeHiddenElements: true,
    }),
  ).toBeNull();
  expect(mockToasts).toEqual([
    expect.objectContaining({ title: "Login filled", tone: "success" }),
  ]);
});

it("shows the screen alone, like a full-screen video, while a phone is turned sideways", async () => {
  const onFullscreenChange = jest.fn();
  await renderConnected({ onFullscreenChange });
  expect(onFullscreenChange).not.toHaveBeenCalled();

  setWindow(844, 390);
  layoutBody(844, 390);
  expect(onFullscreenChange).toHaveBeenLastCalledWith(true);
  expect(screen.queryByTestId("desktop-status")).toBeNull();
  expect(screen.queryByTestId("desktop-trackpad")).toBeNull();
  expect(screen.queryByTestId("desktop-show-keyboard")).toBeNull();
  // 1280x720 fitted to the full height, without a frame.
  const remote = screen.getByTestId("desktop-screen");
  expect(remote).toHaveStyle({ width: 693, height: 390 });
  expect(remote).not.toHaveStyle({ borderWidth: StyleSheet.hairlineWidth });

  setWindow(390, 844);
  layoutBody(390, 700);
  expect(onFullscreenChange).toHaveBeenLastCalledWith(false);
  expect(screen.getByTestId("desktop-status")).toHaveTextContent("Connected");
  expect(screen.getByTestId("desktop-trackpad")).toBeTruthy();
  expect(screen.getByTestId("desktop-show-keyboard")).toBeTruthy();
  // Turning the phone never reloads the desktop page.
  expect(mockPageLoads).toBe(1);
});

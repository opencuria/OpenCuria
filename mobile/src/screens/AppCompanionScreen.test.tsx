import React from "react";
import { BackHandler } from "react-native";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import { AppCompanionScreen } from "./AppCompanionScreen";

type Fixtures = typeof import("../ui/testing.fixtures");
type CompanionNative = typeof import("../apps/companion/companionNative");
type ReactNativeModule = typeof import("react-native");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);

const mockNative = {
  companionReady: jest.fn<undefined, []>(),
  setCompanionTouchMode: jest.fn<
    undefined,
    Parameters<CompanionNative["setCompanionTouchMode"]>
  >(),
  reloadOpenApp: jest.fn(() => Promise.resolve()),
  closeOpenAppFromCompanion: jest.fn(() => Promise.resolve()),
  menuTriggers: jest.fn(() =>
    Promise.resolve({
      shake: true,
      threeFingerPress: true,
      button: true,
    }),
  ),
  setMenuTrigger: jest.fn<
    ReturnType<CompanionNative["setMenuTrigger"]>,
    Parameters<CompanionNative["setMenuTrigger"]>
  >(() =>
    Promise.resolve({
      shake: false,
      threeFingerPress: true,
      button: true,
    }),
  ),
  openListeners: new Set<() => void>(),
};
jest.mock("../apps/companion/companionNative", () => ({
  DEFAULT_MENU_TRIGGERS: { shake: true, threeFingerPress: true, button: true },
  companionReady: () => {
    mockNative.companionReady();
  },
  setCompanionTouchMode: (
    ...args: Parameters<CompanionNative["setCompanionTouchMode"]>
  ) => {
    mockNative.setCompanionTouchMode(...args);
  },
  reloadOpenApp: () => mockNative.reloadOpenApp(),
  closeOpenAppFromCompanion: () => mockNative.closeOpenAppFromCompanion(),
  menuTriggers: () => mockNative.menuTriggers(),
  setMenuTrigger: (...args: Parameters<CompanionNative["setMenuTrigger"]>) =>
    mockNative.setMenuTrigger(...args),
  onCompanionOpen: (listener: () => void) => {
    mockNative.openListeners.add(listener);
    return { remove: () => mockNative.openListeners.delete(listener) };
  },
}));
jest.mock("../apps/companion/companionMemory", () => ({
  lastCompanionChat: jest.fn(() => Promise.resolve("chat-2")),
  rememberCompanionChat: jest.fn(() => Promise.resolve()),
}));
jest.mock("../apps/useApps", () => ({
  useApps: () => ({ rows: [] }),
}));

const mockQuiet = { elapsedMs: 0, levels: [] };
const mockMeter = {
  subscribe: () => () => undefined,
  getSnapshot: () => mockQuiet,
};
const RECORDING = {
  id: "rec-1",
  key: "ws-1|chat-2|native",
  phase: "recording",
  mode: "use",
  surface: { kind: "app", pointable: true },
};
/** The one running recording (`voice/voiceRecording`), null while none. */
const mockRecording = {
  state: null as typeof RECORDING | null,
  finish: jest.fn<undefined, [boolean]>(),
  cancel: jest.fn<undefined, []>(),
  setMode: jest.fn<undefined, [string]>(),
};
jest.mock("../voice/voiceRecording", () => ({
  useActiveRecording: () => mockRecording.state,
  activeRecording: () =>
    mockRecording.state
      ? { id: mockRecording.state.id, meter: mockMeter }
      : null,
  finishRecording: (send: boolean) => {
    mockRecording.finish(send);
  },
  cancelRecording: () => {
    mockRecording.cancel();
  },
  setRecordingMode: (mode: string) => {
    mockRecording.setMode(mode);
  },
}));
const mockAppSurface = jest.fn<undefined, [boolean, unknown]>();
jest.mock("../apps/companion/useAppSurface", () => ({
  useAppSurface: (shown: boolean, app: unknown) => {
    mockAppSurface(shown, app);
  },
}));

const conversations = [
  {
    session_id: "chat-1",
    workspace_id: "ws-1",
    workspace_name: "Demo",
    title: "Older chat",
    status: "idle",
    mode: "build",
    agent_name: "build",
    model: "m",
    unread: false,
    updated_at: "2026-11-24T10:00:00Z",
    last_message_at: "2026-11-24T10:00:00Z",
  },
  {
    session_id: "chat-2",
    workspace_id: "ws-1",
    workspace_name: "Demo",
    title: "Make the button green",
    status: "idle",
    mode: "build",
    agent_name: "build",
    model: "m",
    unread: false,
    updated_at: "2026-11-24T11:00:00Z",
    last_message_at: "2026-11-24T11:00:00Z",
  },
  {
    session_id: "chat-9",
    workspace_id: "ws-other",
    workspace_name: "Other",
    title: "Another workspace",
    status: "idle",
    mode: "build",
    agent_name: "build",
    model: "m",
    unread: false,
    updated_at: "2026-11-24T12:00:00Z",
    last_message_at: "2026-11-24T12:00:00Z",
  },
];
const mockChat = {
  client: { apps: { get: jest.fn() } },
  offline: false,
  chat: {
    activeSessionId: "chat-2",
    activeSession: { id: "chat-2", title: "Make the button green" },
  },
  conversations,
  activeConversation: conversations[1],
  workspace: { id: "ws-1", name: "Demo" },
  draftScope: { workspaceId: "ws-1", sessionId: "chat-2", harnessId: "native" },
  navigationReady: true,
  loading: false,
  ready: true,
  isTransitioning: false,
  actionBusy: false,
  voice: { record: jest.fn(() => Promise.resolve(true)) },
  newChat: jest.fn(),
  openConversation: jest.fn(),
  rename: jest.fn(),
  confirmDelete: jest.fn(),
  markConversation: jest.fn(),
};
const mockOptions: unknown[] = [];
jest.mock("../workspaceChat/useWorkspaceChat", () => ({
  useWorkspaceChat: (options: unknown) => {
    mockOptions.push(options);
    return mockChat;
  },
}));
jest.mock("../workspaceChat/WorkspaceChatView", () => ({
  WorkspaceChatView: ({ sheets }: { sheets?: boolean }) => {
    const { Text } = jest.requireActual<ReactNativeModule>("react-native");
    return (
      <Text testID="workspace-chat">
        {sheets === false ? "chat" : "sheets"}
      </Text>
    );
  },
  WorkspaceChatSheets: () => {
    const { View } = jest.requireActual<ReactNativeModule>("react-native");
    return <View testID="workspace-chat-sheets" />;
  },
}));

const mockSession = {
  client: {
    api: { baseUrl: "https://curia.test/api/v1" },
    apps: { get: jest.fn() },
  },
  session: { organizationId: "org-a" },
  user: { id: 7 },
  offline: false,
  booting: false,
  reconnecting: false,
  retry: jest.fn(),
};
jest.mock("../state/session/SessionContext", () => ({
  useSession: () => mockSession,
}));

const ACCOUNT = "https://curia.test/api/v1|org-a|7";

function renderCompanion(
  props: Partial<React.ComponentProps<typeof AppCompanionScreen>> = {},
) {
  return render(
    <ThemeProvider>
      <AppCompanionScreen
        appId="app-1"
        appName="Todo Demo"
        versionName="1.0.2"
        workspaceId="ws-1"
        scope={ACCOUNT}
        {...props}
      />
    </ThemeProvider>,
  );
}

function rerenderCompanion(view: ReturnType<typeof renderCompanion>) {
  view.rerender(
    <ThemeProvider>
      <AppCompanionScreen
        appId="app-1"
        appName="Todo Demo"
        versionName="1.0.2"
        workspaceId="ws-1"
        scope={ACCOUNT}
      />
    </ThemeProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockOptions.length = 0;
  mockRecording.state = null;
});

describe("AppCompanionScreen", () => {
  it("opens the app's workspace chat where it was left and takes every touch", async () => {
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    expect(mockNative.companionReady).toHaveBeenCalled();
    expect(mockOptions.at(-1)).toMatchObject({
      workspaceId: "ws-1",
      initialSessionId: "chat-2",
    });
    expect(screen.getByText("Make the button green")).toBeTruthy();
    expect(screen.getByText("Todo Demo · Demo")).toBeTruthy();
    expect(mockNative.setCompanionTouchMode).toHaveBeenLastCalledWith("all");
  });

  it("goes back from the chat to the workspace's chats, newest first, and switches between them", async () => {
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    fireEvent.press(screen.getByTestId("companion-chat-back"));
    const list = await screen.findByTestId("companion-chat-list");
    expect(list).toBeTruthy();
    expect(screen.getByText("Chats")).toBeTruthy();
    expect(screen.queryByText("Another workspace")).toBeNull();
    const rows = ["chat-2", "chat-1"].map((id) => screen.getByTestId(id));
    expect(rows).toHaveLength(2);
    fireEvent.press(screen.getByTestId("chat-1"));
    expect(mockChat.openConversation).toHaveBeenCalledWith(conversations[0]);
    await waitFor(() => {
      expect(screen.queryByTestId("companion-chat-list")).toBeNull();
    });
    expect(screen.getByTestId("workspace-chat")).toBeTruthy();
  });

  it("follows the pages on Android Back: chat, chat list, then away", async () => {
    const listen = jest.spyOn(BackHandler, "addEventListener");
    const pressBack = () => {
      act(() => {
        const handler = listen.mock.lastCall?.[1];
        expect(handler?.({ type: "hardwareBackPress", timeStamp: 0 })).toBe(
          true,
        );
      });
    };
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    pressBack();
    expect(await screen.findByTestId("companion-chat-list")).toBeTruthy();
    pressBack();
    // The sheet slides away and hands every touch back to the app.
    await waitFor(() => {
      expect(mockNative.setCompanionTouchMode).toHaveBeenLastCalledWith("none");
    });
    expect(mockNative.closeOpenAppFromCompanion).not.toHaveBeenCalled();
    listen.mockRestore();
  });

  it("records into the chat on screen and hands every other touch to the app", async () => {
    const view = renderCompanion();
    fireEvent.press(await screen.findByTestId("companion-record"));
    await waitFor(() => {
      expect(mockChat.voice.record).toHaveBeenCalled();
    });
    // Recordings over an app keep its sounds playing.
    expect(mockOptions[0]).toMatchObject({ overApp: true });
    // The sheet slides away and the recording bar takes over at once.
    mockRecording.state = RECORDING;
    rerenderCompanion(view);
    expect(await screen.findByTestId("recording-bar")).toBeTruthy();
    expect(screen.getByTestId("recording-mode")).toBeTruthy();
    // The app is what the recording shows now.
    expect(mockAppSurface).toHaveBeenLastCalledWith(true, {
      app_id: "app-1",
      name: "Todo Demo",
      version: "1.0.2",
      platform: "ios",
    });
    // Only the bar's own region stays with the companion.
    const [mode, regions = []] =
      mockNative.setCompanionTouchMode.mock.lastCall ?? [];
    expect(mode).toBe("regions");
    expect(regions).toHaveLength(1);
    expect(regions[0]).toHaveLength(4);
    // Point: the companion takes every touch and shows the laser pointer.
    fireEvent.press(
      screen.getByLabelText("Point: show something without tapping it"),
    );
    expect(mockRecording.setMode).toHaveBeenCalledWith("point");
    expect(mockNative.setCompanionTouchMode).toHaveBeenLastCalledWith("all", [
      regions[0],
    ]);
    mockRecording.state = { ...RECORDING, mode: "point" };
    rerenderCompanion(view);
    expect(screen.getByTestId("companion-pointer-overlay")).toBeTruthy();
    // Done brings the chat back, where the text arrives.
    fireEvent.press(screen.getByTestId("recording-done"));
    expect(mockRecording.finish).toHaveBeenCalledWith(false);
  });

  it("offers Reload and Close app and keeps the last way to open it on", async () => {
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    fireEvent.press(screen.getByTestId("companion-menu"));
    fireEvent.press(await screen.findByLabelText("Open by shaking"));
    await waitFor(() => {
      expect(mockNative.setMenuTrigger).toHaveBeenCalledWith("shake", false);
    });
    fireEvent.press(screen.getByTestId("companion-menu"));
    fireEvent.press(await screen.findByLabelText("Reload app"));
    expect(mockNative.reloadOpenApp).toHaveBeenCalled();
    fireEvent.press(screen.getByTestId("companion-menu"));
    fireEvent.press(await screen.findByLabelText("Close app"));
    expect(mockNative.closeOpenAppFromCompanion).toHaveBeenCalled();
  });

  it("explains instead of chatting when the app belongs to another account", async () => {
    renderCompanion({ scope: "https://curia.test/api/v1|org-b|9" });
    expect(
      await screen.findByText(
        "This app was installed with another OpenCuria account. Switch to that account to chat about it.",
      ),
    ).toBeTruthy();
    expect(screen.queryByTestId("workspace-chat")).toBeNull();
    expect(mockOptions).toHaveLength(0);
  });
});

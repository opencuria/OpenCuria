import { BackHandler } from "react-native";
import { KeyboardEvents } from "react-native-keyboard-controller";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { CompanionSheet } from "../apps/companion/CompanionSheet";
import { rememberCompanionChat } from "../apps/companion/companionMemory";
import { useCompanionSheet } from "../apps/companion/useCompanionChrome";
import { prop } from "../ui/testing.fixtures";
import { showToast } from "../ui/toast";
import { ThemeProvider } from "../ui/theme";
import {
  ACCOUNT,
  RECORDING,
  buttonChat,
  mockAppSurface,
  mockChat,
  mockChatView,
  mockNative,
  mockRecording,
  olderChat,
  resetCompanionMocks,
} from "./companion.fixtures";
import { CompanionWorkspace } from "./CompanionWorkspace";

type Fixtures = typeof import("../ui/testing.fixtures");
type Companion = typeof import("./companion.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("../apps/companion/companionNative", () =>
  jest.requireActual<Companion>("./companion.fixtures").companionNativeModule(),
);
jest.mock("../apps/companion/companionMemory", () => ({
  rememberCompanionChat: jest.fn(() => Promise.resolve()),
}));
jest.mock("../apps/useApps", () => ({ useApps: () => ({ rows: [] }) }));
jest.mock("../voice/voiceRecording", () =>
  jest.requireActual<Companion>("./companion.fixtures").voiceRecordingModule(),
);
jest.mock("../apps/companion/useAppSurface", () =>
  jest.requireActual<Companion>("./companion.fixtures").appSurfaceModule(),
);
jest.mock("../workspaceChat/useWorkspaceChat", () =>
  jest.requireActual<Companion>("./companion.fixtures").workspaceChatModule(),
);
jest.mock("../workspaceChat/WorkspaceChatView", () =>
  jest
    .requireActual<Companion>("./companion.fixtures")
    .workspaceChatViewModule(),
);
jest.mock("../state/session/SessionContext", () =>
  jest.requireActual<Companion>("./companion.fixtures").sessionModule(),
);
jest.mock("../ui/toast", () => ({
  ...jest.requireActual<typeof import("../ui/toast")>("../ui/toast"),
  showToast: jest.fn(),
}));

/** The workspace inside the sheet the companion screen would give it. */
function Companion() {
  const sheet = useCompanionSheet(true);
  return (
    <CompanionWorkspace
      appId="app-1"
      appName="Todo Demo"
      versionName="1.0.2"
      account={ACCOUNT}
      workspaceId="ws-1"
      initialSessionId="chat-2"
      sheet={sheet}
    />
  );
}

function renderCompanion() {
  const view = render(
    <ThemeProvider>
      <Companion />
    </ThemeProvider>,
  );
  return {
    rerender: () => {
      view.rerender(
        <ThemeProvider>
          <Companion />
        </ThemeProvider>,
      );
    },
  };
}

beforeEach(() => {
  resetCompanionMocks();
});

describe("CompanionWorkspace", () => {
  it("shows the chat titled with the app and workspace and takes every touch", async () => {
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    expect(mockChat.options.at(-1)).toMatchObject({
      workspaceId: "ws-1",
      initialSessionId: "chat-2",
    });
    expect(screen.getByText("Make the button green")).toBeTruthy();
    expect(screen.getByText("Todo Demo · Demo")).toBeTruthy();
    expect(mockNative.setCompanionTouchMode).toHaveBeenLastCalledWith("all");
    expect(rememberCompanionChat).toHaveBeenCalledWith(
      ACCOUNT,
      "app-1",
      "chat-2",
    );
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
    expect(mockChat.current.openConversation).toHaveBeenCalledWith(olderChat);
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
      expect(mockChat.current.voice?.record).toHaveBeenCalled();
    });
    // The touches switch to the app right away, before the next render.
    expect(mockNative.setCompanionTouchMode).toHaveBeenCalledWith("regions", [
      expect.any(Array),
    ]);
    // Recordings over an app keep its sounds playing.
    expect(mockChat.options[0]).toMatchObject({ overApp: true });
    // The sheet slides away and the recording bar takes over at once.
    mockRecording.state = RECORDING;
    view.rerender();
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
    view.rerender();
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
    fireEvent.press(await screen.findByLabelText("Close app"));
    expect(mockNative.closeOpenAppFromCompanion).toHaveBeenCalled();
    fireEvent.press(screen.getByTestId("companion-menu"));
    fireEvent.press(await screen.findByLabelText("Reload app"));
    expect(mockNative.reloadOpenApp).toHaveBeenCalled();
    // The sheet makes way for the app starting over.
    await waitFor(() => {
      expect(mockNative.setCompanionTouchMode).toHaveBeenLastCalledWith("none");
    });
  });

  it("names a chat by its list title, its own title, or a placeholder", async () => {
    mockChat.current.activeConversation = {
      ...buttonChat,
      title: "List title",
    };
    mockChat.current.chat.activeSession = { id: "chat-2", title: "Own title" };
    const view = renderCompanion();
    expect(await screen.findByText("List title")).toBeTruthy();
    mockChat.current.activeConversation = { ...buttonChat, title: "" };
    view.rerender();
    expect(screen.getByText("Own title")).toBeTruthy();
    mockChat.current.chat.activeSession = { id: "chat-2", title: "" };
    view.rerender();
    expect(screen.getByText("Chat")).toBeTruthy();
    mockChat.current.chat.activeSession = null;
    mockChat.current.chat.activeSessionId = null;
    view.rerender();
    expect(screen.getByText("New chat")).toBeTruthy();
    mockChat.current.navigationReady = false;
    view.rerender();
    expect(screen.queryByText("New chat")).toBeNull();
  });

  it("starts, renames and deletes chats from the menu", async () => {
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    fireEvent.press(screen.getByTestId("companion-menu"));
    fireEvent.press(await screen.findByLabelText("Rename chat"));
    expect(mockChat.current.rename).toHaveBeenCalledWith(
      mockChat.current.chat.activeSession,
    );
    fireEvent.press(screen.getByTestId("companion-menu"));
    fireEvent.press(await screen.findByLabelText("Delete chat"));
    expect(mockChat.current.confirmDelete).toHaveBeenCalledWith(buttonChat);
    fireEvent.press(screen.getByTestId("companion-menu"));
    fireEvent.press(await screen.findByLabelText("New chat"));
    expect(mockChat.current.newChat).toHaveBeenCalledTimes(1);
  });

  it("disables the chat actions while the chat changes, and offers only New chat offline", async () => {
    mockChat.current.isTransitioning = true;
    mockChat.current.ready = false;
    const view = renderCompanion();
    await screen.findByTestId("workspace-chat");
    fireEvent.press(screen.getByTestId("companion-menu"));
    expect(await screen.findByLabelText("Rename chat")).toBeDisabled();
    expect(screen.getByLabelText("Delete chat")).toBeDisabled();
    expect(screen.getByLabelText("New chat")).toBeDisabled();
    mockChat.current.isTransitioning = false;
    mockChat.current.actionBusy = true;
    view.rerender();
    expect(screen.getByLabelText("Rename chat")).not.toBeDisabled();
    expect(screen.getByLabelText("Delete chat")).toBeDisabled();
    mockChat.current.offline = true;
    view.rerender();
    expect(screen.queryByLabelText("Rename chat")).toBeNull();
    expect(screen.queryByLabelText("Delete chat")).toBeNull();
    expect(screen.getByLabelText("New chat")).toBeTruthy();
  });

  it("offers Record only online, once the chat is shown and can dictate", async () => {
    mockChat.current.offline = true;
    const view = renderCompanion();
    expect(await screen.findByTestId("companion-record")).toBeDisabled();
    mockChat.current.offline = false;
    mockChat.current.navigationReady = false;
    view.rerender();
    expect(screen.getByTestId("companion-record")).toBeDisabled();
    mockChat.current.navigationReady = true;
    mockChat.current.voice = undefined;
    view.rerender();
    expect(screen.getByTestId("companion-record")).toBeDisabled();
  });

  it("stays on the chat when a recording does not start or has no chat to go to", async () => {
    mockChat.current.voice?.record.mockResolvedValueOnce(false);
    const view = renderCompanion();
    fireEvent.press(await screen.findByTestId("companion-record"));
    await waitFor(() => {
      expect(mockChat.current.voice?.record).toHaveBeenCalledTimes(1);
    });
    expect(mockNative.setCompanionTouchMode).not.toHaveBeenCalledWith(
      "regions",
      expect.anything(),
    );
    mockChat.current.draftScope = null;
    view.rerender();
    fireEvent.press(screen.getByTestId("companion-record"));
    expect(mockChat.current.voice?.record).toHaveBeenCalledTimes(1);
  });

  it("brings the chat back at half height when a recording is discarded", async () => {
    mockRecording.state = { ...RECORDING, mode: "point" };
    renderCompanion();
    // While the sheet is open the recording shows the chat, not the app,
    // and pointing has no overlay of its own.
    expect(mockAppSurface).toHaveBeenLastCalledWith(false, expect.anything());
    expect(screen.queryByTestId("companion-pointer-overlay")).toBeNull();
    const keyboard = jest
      .mocked(KeyboardEvents.addListener)
      .mock.calls.find(([name]) => name === "keyboardWillShow")?.[1];
    act(() => {
      keyboard?.({
        height: 300,
        duration: 250,
        timestamp: 0,
        target: 0,
        type: "default",
        appearance: "light",
      });
    });
    fireEvent.press(await screen.findByTestId("companion-chat-back"));
    // Over the chat list the bar takes over from the composer.
    expect(await screen.findByTestId("recording-bar")).toBeTruthy();
    expect(screen.queryByTestId("recording-mode")).toBeNull();
    fireEvent.press(screen.getByLabelText("Discard recording"));
    expect(mockRecording.cancel).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId("workspace-chat")).toBeTruthy();
    expect(prop(screen.UNSAFE_getByType(CompanionSheet), "detent")).toBe(
      "half",
    );
  });

  it("starts a chat from the chat list", async () => {
    renderCompanion();
    fireEvent.press(await screen.findByTestId("companion-chat-back"));
    fireEvent.press(await screen.findByTestId("companion-chats-new"));
    expect(mockChat.current.newChat).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId("workspace-chat")).toBeTruthy();
  });

  it("shows the chat without its own sheets and explains offline what opens", async () => {
    mockChat.current.offline = true;
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    const chatProps = mockChatView.mock.calls
      .map(([props]) => props)
      .find((props) => props["sheets"] === false);
    expect(chatProps).toMatchObject({
      sheets: false,
      scopeKey: `${ACCOUNT}:ws-1`,
      emptyText: "Open a saved chat from the chat list.",
      offlineMessage:
        "You’re offline. Saved chats of this workspace still open.",
    });
    const openSettings = chatProps?.["onOpenSettings"];
    if (typeof openSettings !== "function")
      throw new Error("No settings link.");
    Reflect.apply(openSettings, undefined, []);
    expect(showToast).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Set this up in OpenCuria" }),
    );
  });

  it("grows the sheet to full height when the keyboard comes", async () => {
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    const listener = jest
      .mocked(KeyboardEvents.addListener)
      .mock.calls.find(([name]) => name === "keyboardWillShow")?.[1];
    act(() => {
      listener?.({
        height: 300,
        duration: 250,
        timestamp: 0,
        target: 0,
        type: "default",
        appearance: "light",
      });
    });
    expect(prop(screen.UNSAFE_getByType(CompanionSheet), "detent")).toBe(
      "full",
    );
  });
});

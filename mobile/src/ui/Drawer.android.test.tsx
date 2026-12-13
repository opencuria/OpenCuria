import { BackHandler } from "react-native";
import { fireEvent, screen } from "@testing-library/react-native";
import { renderDrawer, subagent } from "./Drawer.fixtures";

// The sidebar slides in beneath the chat; NativeScreen, IconButton and
// NativeMenu are the shared stand-ins. The app's tests replace the drawer.
jest.unmock("./Drawer");
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

afterEach(() => {
  jest.restoreAllMocks();
});

describe("Drawer (Android)", () => {
  it("opens the sidebar, starts chats and opens the tools from the bar", () => {
    const { onOpen, onCreate, onTools } = renderDrawer({}, "light");
    expect(screen.getByText("Transcript")).toBeTruthy();
    fireEvent.press(screen.getByTestId("main-menu"));
    expect(onOpen).toHaveBeenCalledTimes(1);
    fireEvent.press(screen.getByTestId("new-chat"));
    expect(onCreate).toHaveBeenCalledTimes(1);
    fireEvent.press(screen.getByTestId("workspace-tools"));
    expect(onTools).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("chat-back")).toBeNull();
  });

  it("disables New chat and the tools as asked", () => {
    renderDrawer({ canCreate: false, canOpenTools: false });
    expect(screen.getByTestId("new-chat")).toBeDisabled();
    expect(screen.getByTestId("workspace-tools")).toBeDisabled();
  });

  it("offers the overflow menu and leaves it out when empty", () => {
    const { onMenuAction } = renderDrawer();
    fireEvent.press(screen.getByTestId("chat-menu"));
    fireEvent.press(screen.getByRole("button", { name: "Rename" }));
    expect(onMenuAction).toHaveBeenCalledWith("rename");
    renderDrawer({ menuActions: [] });
    expect(screen.queryByTestId("chat-menu")).toBeNull();
  });

  it("shows a subagent with back and its title, keeping only the menu", () => {
    const onBack = jest.fn();
    renderDrawer({ detail: { ...subagent, onBack } });
    fireEvent.press(screen.getByRole("button", { name: "Back to Fix tests" }));
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("chat-detail-title")).toHaveProp(
      "accessibilityLabel",
      "Map the API, Explorer · Working…",
    );
    expect(screen.queryByTestId("main-menu")).toBeNull();
    expect(screen.queryByTestId("new-chat")).toBeNull();
    expect(screen.getByTestId("chat-menu")).toBeTruthy();
    renderDrawer({ detail: { ...subagent, onBack }, menuActions: [] });
    expect(screen.queryByTestId("chat-menu")).toBeNull();
  });

  it("leaves a subagent for its parent on the system back button", () => {
    const listen = jest.spyOn(BackHandler, "addEventListener");
    const onBack = jest.fn();
    renderDrawer({ detail: { ...subagent, onBack } });
    expect(listen).toHaveBeenCalledWith(
      "hardwareBackPress",
      expect.any(Function),
    );
    const handler = listen.mock.lastCall?.[1];
    expect(handler?.({ type: "hardwareBackPress", timeStamp: 0 })).toBe(true);
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it("lets an open sidebar or the main chat keep the back button", () => {
    const listen = jest.spyOn(BackHandler, "addEventListener");
    renderDrawer({ detail: { ...subagent, onBack: jest.fn() }, visible: true });
    renderDrawer();
    // Only the open sidebar listens (it closes itself), never the subagent.
    expect(listen).toHaveBeenCalledTimes(1);
  });
});

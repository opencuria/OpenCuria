import { act, fireEvent, render, screen } from "@testing-library/react-native";
import {
  KeyboardController,
  useKeyboardState,
} from "react-native-keyboard-controller";
import { ThemeProvider } from "../../ui/theme";
import { TerminalPanel } from "./TerminalPanel";
import { releaseTerminalSessions } from "./terminalSession";
import { actAsync } from "../../ui/testing.fixtures";
import { base64, fakeClient, started, type Fake } from "./terminal.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
// Tests have no libghostty view: the panel shows its text fallback.
jest.mock("./nativeTerminalModule", () => ({
  resolveNativeTerminalSurfaceView: () => null,
  hasNativeTerminalSurface: () => false,
}));
jest.mock("expo-clipboard", () => ({
  getStringAsync: jest.fn(() => Promise.resolve("pasted\n")),
}));

const clients: Fake["client"][] = [];

async function renderPanel(fake: Fake, active = true) {
  clients.push(fake.client);
  const onInsertIntoChat = jest.fn();
  render(
    <ThemeProvider>
      <TerminalPanel
        client={fake.client}
        workspaceId="ws"
        workspaceName="Workspace"
        active={active}
        media={null}
        bottomInset={0}
        onInsertIntoChat={onInsertIntoChat}
      />
    </ThemeProvider>,
  );
  await actAsync(() => undefined);
  return { onInsertIntoChat };
}

function openMenu(action: string) {
  fireEvent.press(screen.getByTestId("terminal-menu"));
  fireEvent.press(screen.getByLabelText(action));
}

type KeyboardState = Parameters<
  NonNullable<Parameters<typeof useKeyboardState>[0]>
>[0];

/** The keyboard as react-native-keyboard-controller reports it. */
function showKeyboard(isVisible: boolean) {
  const state: KeyboardState = {
    isVisible,
    height: isVisible ? 300 : 0,
    duration: 250,
    timestamp: 0,
    target: 1,
    type: "default",
    appearance: "dark",
  };
  jest.mocked(KeyboardController.isVisible).mockReturnValue(isVisible);
  jest
    .mocked(useKeyboardState)
    .mockImplementation((selector) => (selector ? selector(state) : state));
}

afterEach(() => {
  for (const client of clients.splice(0)) releaseTerminalSessions(client);
  showKeyboard(false);
});

it("starts the shell when shown and reports its status", async () => {
  const fake = fakeClient();
  await renderPanel(fake);
  expect(fake.terminal.start).toHaveBeenCalledWith("ws", 80, 24);
  expect(screen.getByTestId("terminal-status")).toHaveTextContent("Starting…");
  started(fake);
  expect(screen.getByTestId("terminal-status")).toHaveTextContent("Running");
});

it("leaves an inactive panel alone", async () => {
  const fake = fakeClient();
  await renderPanel(fake, false);
  expect(fake.terminal.start).not.toHaveBeenCalled();
  expect(screen.getByText("No terminal")).toBeTruthy();
});

it("sends typed lines with a carriage return and ctrl-c", async () => {
  const fake = fakeClient();
  await renderPanel(fake);
  started(fake);
  fireEvent(
    screen.getByPlaceholderText("Type and press return"),
    "submitEditing",
    {
      nativeEvent: { text: "ls" },
    },
  );
  fireEvent.press(screen.getByLabelText("Send Ctrl-C"));
  expect(fake.terminal.input.mock.calls).toEqual([
    ["ws", "term", base64("ls\r")],
    ["ws", "term", base64("\u0003")],
  ]);
});

it("offers a retry when the terminal cannot start", async () => {
  const fake = fakeClient();
  fake.terminal.start.mockRejectedValueOnce(new Error("Workspace is stopped"));
  await renderPanel(fake);
  expect(screen.getByText("Terminal unavailable")).toBeTruthy();
  expect(screen.getByText("Workspace is stopped")).toBeTruthy();
  await actAsync(() => {
    fireEvent.press(screen.getByTestId("terminal-retry"));
  });
  expect(fake.terminal.start).toHaveBeenCalledTimes(2);
});

it("starts a new shell after the old one ended", async () => {
  const fake = fakeClient();
  await renderPanel(fake);
  started(fake);
  act(() => {
    fake.emit("terminal:closed", { workspace_id: "ws", terminal_id: "term" });
  });
  expect(screen.getByText("Shell ended")).toBeTruthy();
  await actAsync(() => {
    fireEvent.press(screen.getByTestId("terminal-start"));
  });
  expect(fake.terminal.start).toHaveBeenCalledTimes(2);
});

it("changes the text size and restarts from the menu", async () => {
  const fake = fakeClient();
  await renderPanel(fake);
  started(fake);
  openMenu("Smaller text (10.0 pt)");
  openMenu("Smaller text (9.5 pt)");
  openMenu("Larger text (10.0 pt)");
  expect(screen.queryByLabelText("Add visible output to chat")).toBeNull();
  fireEvent.press(screen.getByTestId("terminal-menu"));
  await actAsync(() => {
    fireEvent.press(screen.getByLabelText("Restart terminal"));
  });
  expect(fake.terminal.close).toHaveBeenCalledWith("ws", "term");
  expect(fake.terminal.start).toHaveBeenCalledTimes(2);
});

it("sends modified keys from the accessory above the keyboard", async () => {
  showKeyboard(true);
  const fake = fakeClient();
  await renderPanel(fake);
  started(fake);
  fireEvent.press(screen.getByTestId("terminal-key-up"));
  fireEvent.press(screen.getByTestId("terminal-key-ctrl"));
  fireEvent.press(screen.getByTestId("terminal-key-up"));
  fireEvent.press(screen.getByTestId("terminal-key-alt"));
  fireEvent.press(screen.getByTestId("terminal-key-tab"));
  expect(fake.terminal.input.mock.calls.map((call) => call[2])).toEqual([
    base64("\u001b[A"),
    base64("\u001b[1;5A"),
    base64("\u001b\t"),
  ]);
  await actAsync(() => {
    fireEvent.press(screen.getByTestId("terminal-key-paste"));
  });
  expect(fake.terminal.input.mock.calls.at(-1)?.[2]).toBe(base64("pasted\r"));
  fireEvent.press(screen.getByTestId("terminal-dismiss-keyboard"));
  expect(screen.queryByTestId("terminal-accessory")).toBeNull();
});

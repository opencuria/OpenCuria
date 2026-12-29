import { ActivityIndicator } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider, getTheme } from "../../ui/theme";
import type { TerminalStatus } from "./terminalSession";
import { terminalThemeFor } from "./terminalTheme";
import {
  ShellEnded,
  TerminalKeyboardControls,
  TerminalStatusBar,
  TerminalUnavailable,
} from "./terminalPanelParts";
import type {
  TerminalKeyboard,
  TerminalKeys,
  TerminalMenu,
} from "./useTerminalControls";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

function wrap(node: React.JSX.Element) {
  return render(<ThemeProvider>{node}</ThemeProvider>);
}

function terminalMenu(): TerminalMenu {
  return {
    actions: [{ id: "clear", title: "Clear" }],
    select: jest.fn(),
    fontSize: 10.5,
    captureRequest: 0,
    captured: jest.fn(),
  };
}

describe("TerminalStatusBar", () => {
  it.each<[TerminalStatus, string]>([
    ["idle", "Not started"],
    ["starting", "Starting…"],
    ["running", "Running"],
    ["ended", "Ended"],
    ["error", "Unavailable"],
  ])("labels the %s status", (status, label) => {
    wrap(
      <TerminalStatusBar
        status={status}
        interrupted={false}
        menu={terminalMenu()}
      />,
    );
    expect(screen.getByTestId("terminal-status")).toHaveTextContent(label);
  });

  it("says that a running shell waits for the connection", () => {
    wrap(
      <TerminalStatusBar status="running" interrupted menu={terminalMenu()} />,
    );
    expect(screen.getByTestId("terminal-status")).toHaveTextContent(
      "Reconnecting…",
    );
    expect(screen.UNSAFE_queryByType(ActivityIndicator)).not.toBeNull();
  });

  it("spins only while the shell starts", () => {
    wrap(
      <TerminalStatusBar
        status="starting"
        interrupted={false}
        menu={terminalMenu()}
      />,
    );
    expect(screen.UNSAFE_queryByType(ActivityIndicator)).not.toBeNull();
    screen.unmount();
    wrap(
      <TerminalStatusBar
        status="running"
        interrupted={false}
        menu={terminalMenu()}
      />,
    );
    expect(screen.UNSAFE_queryByType(ActivityIndicator)).toBeNull();
  });

  it("runs the chosen option of the menu", () => {
    const menu = terminalMenu();
    wrap(
      <TerminalStatusBar status="running" interrupted={false} menu={menu} />,
    );
    fireEvent.press(screen.getByTestId("terminal-menu"));
    fireEvent.press(screen.getByLabelText("Clear"));
    expect(menu.select).toHaveBeenCalledWith("clear");
  });
});

describe("TerminalUnavailable", () => {
  it("explains a failed start with its reason and retries", () => {
    const onRetry = jest.fn();
    wrap(
      <TerminalUnavailable
        failed
        error="Workspace is stopped"
        onRetry={onRetry}
      />,
    );
    expect(screen.getByText("Terminal unavailable")).toBeTruthy();
    expect(screen.getByText("Workspace is stopped")).toBeTruthy();
    fireEvent.press(screen.getByTestId("terminal-retry"));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("says there is no terminal yet without an error", () => {
    wrap(
      <TerminalUnavailable failed={false} error={null} onRetry={jest.fn()} />,
    );
    expect(screen.getByText("No terminal")).toBeTruthy();
    expect(screen.queryByText("Terminal unavailable")).toBeNull();
  });
});

describe("ShellEnded", () => {
  it("starts a new shell", () => {
    const onStart = jest.fn();
    wrap(<ShellEnded bottomInset={20} onStart={onStart} />);
    expect(screen.getByText("Shell ended")).toBeTruthy();
    fireEvent.press(screen.getByTestId("terminal-start"));
    expect(onStart).toHaveBeenCalledTimes(1);
  });
});

describe("TerminalKeyboardControls", () => {
  const terminalTheme = terminalThemeFor(getTheme("dark"));

  function keyboardState(patch: Partial<TerminalKeyboard>): TerminalKeyboard {
    return {
      accessoryVisible: false,
      keyboardVisible: false,
      surfaceBottom: 0,
      focusRequest: 0,
      show: jest.fn(),
      dismiss: jest.fn(),
      ...patch,
    };
  }

  function controls(
    keyboard: TerminalKeyboard,
    showButton = true,
    pendingModifier: TerminalKeys["pendingModifier"] = null,
  ) {
    const keys: TerminalKeys = {
      pendingModifier,
      write: jest.fn(),
      pressKey: jest.fn(),
    };
    wrap(
      <TerminalKeyboardControls
        keyboard={keyboard}
        keys={keys}
        showButton={showButton}
        bottomInset={0}
        terminalTheme={terminalTheme}
      />,
    );
    return keys;
  }

  it("maps accessory keys to their actions and marks the armed modifier", () => {
    const keyboard = keyboardState({
      accessoryVisible: true,
      keyboardVisible: true,
    });
    const keys = controls(keyboard, true, "meta");
    fireEvent.press(screen.getByTestId("terminal-key-tab"));
    expect(keys.pressKey).toHaveBeenCalledWith({
      kind: "send",
      key: "tab",
      label: "tab",
      data: "\t",
    });
    expect(screen.getByTestId("terminal-key-alt")).toBeSelected();
    expect(screen.getByTestId("terminal-key-ctrl")).not.toBeSelected();
    fireEvent.press(screen.getByTestId("terminal-dismiss-keyboard"));
    expect(keyboard.dismiss).toHaveBeenCalledTimes(1);
  });

  it("offers the keyboard for a visible shell while it is hidden", () => {
    const keyboard = keyboardState({});
    controls(keyboard);
    expect(screen.queryByTestId("terminal-accessory")).toBeNull();
    fireEvent.press(screen.getByTestId("terminal-show-keyboard"));
    expect(keyboard.show).toHaveBeenCalledTimes(1);
  });

  it("offers nothing while the keyboard shows or without a visible shell", () => {
    controls(keyboardState({ keyboardVisible: true }));
    expect(screen.queryByTestId("terminal-show-keyboard")).toBeNull();
    screen.unmount();
    controls(keyboardState({}), false);
    expect(screen.queryByTestId("terminal-show-keyboard")).toBeNull();
    expect(screen.queryByTestId("terminal-accessory")).toBeNull();
  });
});

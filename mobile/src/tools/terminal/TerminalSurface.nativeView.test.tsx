import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { getTheme } from "../../ui/theme";
import { actAsync } from "../../ui/testing.fixtures";
import { getTerminalSession, releaseTerminalSessions } from "./terminalSession";
import { base64, fakeClient, started, type Fake } from "./terminal.fixtures";
import { buildGhosttyThemeConfig, terminalThemeFor } from "./terminalTheme";
import { TerminalSurface } from "./TerminalSurface";

/** Every `writeOutput(data, reset)` the native view received, in order. */
const mockWrites: [string, boolean][] = [];

// The libghostty view: a View with the props, its handle records writes.
jest.mock("./nativeTerminalModule", () => {
  const React = require("react") as typeof import("react");
  const { View } = require("react-native") as typeof import("react-native");
  const NativeView = React.forwardRef(function NativeView(
    props: object,
    ref: React.Ref<unknown>,
  ) {
    React.useImperativeHandle(ref, () => ({
      writeOutput: (data: string, reset: boolean) => {
        mockWrites.push([data, reset]);
        return Promise.resolve();
      },
    }));
    return React.createElement(View, { ...props, testID: "native-terminal" });
  });
  return { resolveNativeTerminalSurfaceView: () => NativeView };
});

const clients: Fake["client"][] = [];
const theme = terminalThemeFor(getTheme("dark"));

interface SurfaceOptions {
  isRunning?: boolean;
  keyboardFocusRequest?: number;
}

async function surface(options: SurfaceOptions = {}) {
  const fake = fakeClient();
  clients.push(fake.client);
  const session = getTerminalSession(fake.client, "ws");
  session.start();
  await actAsync(() => undefined);
  started(fake);
  const onInput = jest.fn();
  const onResize = jest.fn();
  const onCapture = jest.fn();
  render(
    <TerminalSurface
      session={session}
      terminalKey="ws"
      fontSize={11}
      theme={theme}
      scheme="dark"
      isRunning={options.isRunning ?? true}
      keyboardFocusRequest={options.keyboardFocusRequest ?? 3}
      captureRequest={2}
      onCapture={onCapture}
      onInput={onInput}
      onResize={onResize}
    />,
  );
  const output = (text: string) => {
    act(() => {
      fake.emit("terminal:output", {
        workspace_id: "ws",
        terminal_id: "term",
        data: base64(text),
      });
    });
  };
  return { session, onInput, onResize, onCapture, output };
}

const view = () => screen.getByTestId("native-terminal");

/** The native view measured its grid (its first event once mounted). */
async function measured(cols = 90, rows = 30) {
  await actAsync(() => {
    fireEvent(view(), "resize", { nativeEvent: { cols, rows } });
  });
}

beforeEach(() => {
  mockWrites.length = 0;
});
afterEach(() => {
  for (const client of clients.splice(0)) releaseTerminalSessions(client);
});

describe("TerminalSurface: libghostty view", () => {
  it("passes the theme, size and requests to the native view", async () => {
    await surface();
    expect(view()).toHaveProp("themeConfig", buildGhosttyThemeConfig(theme));
    expect(view()).toHaveProp("backgroundColor", theme.background);
    expect(view()).toHaveProp("appearanceScheme", "dark");
    expect(view()).toHaveProp("fontSize", 11);
    expect(view()).toHaveProp("focusRequest", 3);
    expect(view()).toHaveProp("captureRequest", 2);
    expect(view()).toHaveProp("autoFocus", true);
  });

  it("asks for no keyboard focus without a running shell", async () => {
    await surface({ isRunning: false });
    expect(view()).toHaveProp("focusRequest", 0);
  });

  it("replays the history once the view measured itself, then streams output in order", async () => {
    const { output, onResize } = await surface();
    output("before ");
    expect(mockWrites).toEqual([]);
    await measured();
    expect(onResize).toHaveBeenCalledWith({ cols: 90, rows: 30 });
    output("one ");
    output("two");
    await actAsync(() => undefined);
    expect(mockWrites).toEqual([
      ["before ", true],
      ["one ", false],
      ["two", false],
    ]);
  });

  it("replaces the shown output when the history is replaced", async () => {
    const { session, output } = await surface();
    output("old");
    await measured();
    act(() => {
      session.clear();
    });
    await actAsync(() => undefined);
    expect(mockWrites.at(-1)).toEqual(["", true]);
    output("new");
    await actAsync(() => undefined);
    expect(mockWrites.at(-1)).toEqual(["new", false]);
  });

  it("forwards typing only while the shell runs", async () => {
    const running = await surface();
    fireEvent(view(), "input", { nativeEvent: { data: "x" } });
    expect(running.onInput).toHaveBeenCalledWith("x");
    screen.unmount();
    const stopped = await surface({ isRunning: false });
    fireEvent(view(), "input", { nativeEvent: { data: "x" } });
    expect(stopped.onInput).not.toHaveBeenCalled();
  });

  it("hands the captured visible text on", async () => {
    const { onCapture } = await surface();
    fireEvent(view(), "capture", { nativeEvent: { text: "$ ls" } });
    expect(onCapture).toHaveBeenCalledWith("$ ls");
  });

  it("drops queued and later writes once it unmounted", async () => {
    const { output } = await surface();
    await measured();
    output("queued");
    screen.unmount();
    output("late");
    await actAsync(() => undefined);
    expect(mockWrites.map(([data]) => data)).toEqual([""]);
  });
});

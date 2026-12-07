import { createRef } from "react";
import { TextInput } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { getTheme } from "../../ui/theme";
import { actAsync, field } from "../../ui/testing.fixtures";
import { getTerminalSession, releaseTerminalSessions } from "./terminalSession";
import { base64, fakeClient, started, type Fake } from "./terminal.fixtures";
import { terminalThemeFor } from "./terminalTheme";
import { TerminalSurface, type TerminalSurfaceHandle } from "./TerminalSurface";

// Tests have no libghostty view: the surface is the text fallback.
jest.mock("./nativeTerminalModule", () => ({
  resolveNativeTerminalSurfaceView: () => null,
}));

const clients: Fake["client"][] = [];
const theme = terminalThemeFor(getTheme("light"));

async function surface(isRunning = true) {
  const fake = fakeClient();
  clients.push(fake.client);
  const session = getTerminalSession(fake.client, "ws");
  session.start();
  await actAsync(() => undefined);
  started(fake);
  const onInput = jest.fn();
  const onResize = jest.fn();
  const ref = createRef<TerminalSurfaceHandle>();
  render(
    <TerminalSurface
      ref={ref}
      session={session}
      terminalKey="ws"
      fontSize={10}
      theme={theme}
      scheme="light"
      isRunning={isRunning}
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
  return { session, onInput, onResize, ref, output };
}

/** Let the next animation frame run. */
const nextFrame = () =>
  act(async () => {
    await new Promise((resolve) => requestAnimationFrame(resolve));
  });

const input = () => screen.getByPlaceholderText("Type and press return");

afterEach(() => {
  for (const client of clients.splice(0)) releaseTerminalSessions(client);
});

describe("TerminalSurface: text fallback", () => {
  it("shows a prompt until output arrives and repaints output once a frame", async () => {
    const { output } = await surface();
    expect(screen.getByText("$")).toBeTruthy();
    output("hello ");
    output("world");
    expect(screen.queryByText("hello world")).toBeNull();
    await nextFrame();
    expect(screen.getByText("hello world")).toBeTruthy();
  });

  it("shows a cleared screen at once", async () => {
    const { session, output } = await surface();
    output("old");
    await nextFrame();
    act(() => {
      session.clear();
    });
    expect(screen.queryByText("old")).toBeNull();
  });

  it("sends a typed line with a carriage return and empties the input", async () => {
    const { onInput } = await surface();
    fireEvent(input(), "submitEditing", { nativeEvent: { text: "ls -la" } });
    expect(onInput).toHaveBeenCalledWith("ls -la\r");
    expect(
      field(screen.UNSAFE_getByType(TextInput).instance, "clear"),
    ).toHaveBeenCalled();
    onInput.mockClear();
    fireEvent(input(), "submitEditing", { nativeEvent: { text: "" } });
    expect(onInput).not.toHaveBeenCalled();
  });

  it("sends ctrl-c while the shell runs and locks the input otherwise", async () => {
    const running = await surface();
    fireEvent.press(screen.getByLabelText("Send Ctrl-C"));
    expect(running.onInput).toHaveBeenCalledWith("\u0003");
    expect(input()).toHaveProp("editable", true);
    screen.unmount();

    await surface(false);
    expect(screen.getByLabelText("Send Ctrl-C")).toBeDisabled();
    expect(input()).toHaveProp("editable", false);
  });

  it.each([
    [620, 270, { cols: 100, rows: 20 }],
    [10, 10, { cols: 20, rows: 5 }],
    [10_000, 10_000, { cols: 400, rows: 200 }],
  ])(
    "estimates the grid of a %i x %i layout within its bounds",
    async (width, height, grid) => {
      const { onResize } = await surface();
      fireEvent(screen.root, "layout", {
        nativeEvent: { layout: { x: 0, y: 0, width, height } },
      });
      expect(onResize).toHaveBeenCalledWith(grid);
    },
  );

  it("focuses its input after a frame when asked for the keyboard", async () => {
    const { ref } = await surface();
    const instance: unknown = screen.UNSAFE_getByType(TextInput).instance;
    const focus = field(instance, "focus");
    const blur = field(instance, "blur");
    act(() => {
      ref.current?.focusKeyboard();
    });
    expect(blur).toHaveBeenCalled();
    await nextFrame();
    expect(focus).toHaveBeenCalled();
  });
});

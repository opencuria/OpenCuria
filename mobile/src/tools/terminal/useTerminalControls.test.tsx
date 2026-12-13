import { act, renderHook } from "@testing-library/react-native";
import {
  KeyboardController,
  KeyboardEvents,
  useKeyboardState,
} from "react-native-keyboard-controller";
import * as Clipboard from "expo-clipboard";
import { present } from "../../platform/expectations.fixtures";
import { actAsync } from "../../ui/testing.fixtures";
import { KEY_ACCESSORY_HEIGHT } from "../KeyAccessoryBar";
import { createTerminalPasteSession } from "./terminalPaste";
import { getTerminalSession, releaseTerminalSessions } from "./terminalSession";
import { base64, fakeClient, started, type Fake } from "./terminal.fixtures";
import type { TerminalSurfaceHandle } from "./TerminalSurface";
import {
  TOOLBAR,
  useTerminalKeyboard,
  useTerminalKeys,
  useTerminalMenu,
  type ToolbarAction,
} from "./useTerminalControls";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("expo-clipboard", () => ({
  getStringAsync: jest.fn(() => Promise.resolve("pasted")),
}));

const clients: Fake["client"][] = [];

/** A running shell of a fresh client: writes reach `terminal.input`. */
async function runningSession() {
  const fake = fakeClient();
  clients.push(fake.client);
  const session = getTerminalSession(fake.client, "ws");
  session.start();
  await actAsync(() => undefined);
  started(fake);
  return { fake, session };
}

/** What the shell received, decoded. */
function sent(fake: Fake): string[] {
  return fake.terminal.input.mock.calls.map(([, , data]) =>
    Buffer.from(data, "base64").toString("utf8"),
  );
}

function key(id: string): ToolbarAction {
  return present(TOOLBAR.find((action) => action.key === id));
}

afterEach(() => {
  for (const client of clients.splice(0)) releaseTerminalSessions(client);
});

describe("useTerminalKeys", () => {
  async function keys() {
    const { fake, session } = await runningSession();
    const pasteSession = createTerminalPasteSession();
    pasteSession.reset(true);
    const hook = renderHook(() => useTerminalKeys(session, pasteSession));
    return { fake, session, hook };
  }

  it("writes typed text as it is", async () => {
    const { fake, hook } = await keys();
    act(() => {
      hook.result.current.write("ls");
    });
    expect(fake.terminal.input).toHaveBeenCalledWith(
      "ws",
      "term",
      base64("ls"),
    );
  });

  it("applies an armed modifier to the next key only", async () => {
    const { fake, hook } = await keys();
    act(() => {
      hook.result.current.pressKey(key("ctrl"));
    });
    expect(hook.result.current.pendingModifier).toBe("ctrl");
    act(() => {
      hook.result.current.write("c");
    });
    expect(hook.result.current.pendingModifier).toBeNull();
    act(() => {
      hook.result.current.write("c");
    });
    expect(sent(fake)).toEqual(["\u0003", "c"]);
  });

  it("disarms a modifier pressed twice and switches to another one", async () => {
    const { hook } = await keys();
    act(() => {
      hook.result.current.pressKey(key("ctrl"));
    });
    act(() => {
      hook.result.current.pressKey(key("ctrl"));
    });
    expect(hook.result.current.pendingModifier).toBeNull();
    act(() => {
      hook.result.current.pressKey(key("ctrl"));
    });
    act(() => {
      hook.result.current.pressKey(key("alt"));
    });
    expect(hook.result.current.pendingModifier).toBe("meta");
  });

  it("sends accessory keys through the armed modifier", async () => {
    const { fake, hook } = await keys();
    act(() => {
      hook.result.current.pressKey(key("alt"));
    });
    act(() => {
      hook.result.current.pressKey(key("up"));
    });
    act(() => {
      hook.result.current.pressKey(key("esc"));
    });
    expect(sent(fake)).toEqual(["\u001b[1;3A", "\u001b"]);
  });

  it("pastes the clipboard for ctrl+v and the paste key", async () => {
    const { fake, hook } = await keys();
    act(() => {
      hook.result.current.pressKey(key("ctrl"));
    });
    await actAsync(() => {
      hook.result.current.write("v");
    });
    act(() => {
      hook.result.current.pressKey(key("ctrl"));
    });
    await actAsync(() => {
      hook.result.current.pressKey(key("paste"));
    });
    expect(hook.result.current.pendingModifier).toBeNull();
    expect(sent(fake)).toEqual(["pasted", "pasted"]);
    expect(Clipboard.getStringAsync).toHaveBeenCalledTimes(2);
  });

  it("clears the screen and drops an armed modifier", async () => {
    const { fake, session, hook } = await keys();
    fake.emit("terminal:output", {
      workspace_id: "ws",
      terminal_id: "term",
      data: base64("old output"),
    });
    expect(session.getHistory()).toBe("old output");
    act(() => {
      hook.result.current.pressKey(key("ctrl"));
    });
    act(() => {
      hook.result.current.pressKey(key("clear"));
    });
    expect(session.getHistory()).toBe("");
    expect(hook.result.current.pendingModifier).toBeNull();
    expect(sent(fake)).toEqual(["\u000c"]);
  });
});

describe("useTerminalMenu", () => {
  async function menu(isRunning = true, canAttach = true) {
    const { fake, session } = await runningSession();
    const hook = renderHook(() =>
      useTerminalMenu({ session, isRunning, canAttach }),
    );
    const action = (id: string) =>
      present(hook.result.current.actions.find((entry) => entry.id === id));
    const select = (id: string) => {
      act(() => {
        hook.result.current.select(id);
      });
    };
    return { fake, session, hook, action, select };
  }

  /** Step the shared size back to the default 10.5 pt. */
  async function resetSize() {
    const { hook, select } = await menu();
    while (hook.result.current.fontSize > 10.5) select("font-decrease");
    while (hook.result.current.fontSize < 10.5) select("font-increase");
  }

  beforeEach(resetSize);

  it("names the next text sizes and shares the size with later terminals", async () => {
    const first = await menu();
    expect(first.action("font-decrease").title).toBe("Smaller text (10.0 pt)");
    expect(first.action("font-increase").title).toBe("Larger text (11.0 pt)");
    first.select("font-increase");
    expect(first.hook.result.current.fontSize).toBe(11);
    expect((await menu()).hook.result.current.fontSize).toBe(11);
  });

  it("stops at the smallest and the largest size", async () => {
    const { hook, action, select } = await menu();
    for (let step = 0; step < 20; step += 1) select("font-decrease");
    expect(hook.result.current.fontSize).toBe(6);
    expect(action("font-decrease").disabled).toBe(true);
    expect(action("font-increase").disabled).toBe(false);
    for (let step = 0; step < 20; step += 1) select("font-increase");
    expect(hook.result.current.fontSize).toBe(14);
    expect(action("font-increase").disabled).toBe(true);
    expect(action("font-increase").title).toBe("Larger text (14.0 pt)");
  });

  it("asks for the visible output and resets the request once it arrived", async () => {
    const { hook, action, select } = await menu();
    expect(action("attach").disabled).toBe(false);
    select("attach");
    expect(hook.result.current.captureRequest).toBe(1);
    expect(KeyboardController.dismiss).toHaveBeenCalled();
    act(() => {
      hook.result.current.captured();
    });
    expect(hook.result.current.captureRequest).toBe(0);
    select("attach");
    expect(hook.result.current.captureRequest).toBe(2);
  });

  it("offers attaching only where the chat takes it and while the shell runs", async () => {
    const chatless = await menu(true, false);
    expect(
      chatless.hook.result.current.actions.map((entry) => entry.id),
    ).toEqual(["font-decrease", "font-increase", "clear", "restart"]);
    const stopped = await menu(false, true);
    expect(stopped.action("attach").disabled).toBe(true);
    expect(stopped.action("clear").disabled).toBe(true);
    expect(stopped.action("restart").disabled).toBeUndefined();
  });

  it("clears and restarts the shell", async () => {
    const { fake, session, select } = await menu();
    fake.emit("terminal:output", {
      workspace_id: "ws",
      terminal_id: "term",
      data: base64("output"),
    });
    select("clear");
    expect(session.getHistory()).toBe("");
    select("restart");
    expect(fake.terminal.close).toHaveBeenCalledWith("ws", "term");
    expect(fake.terminal.start).toHaveBeenCalledTimes(2);
  });

  it("ignores unknown actions", async () => {
    const { fake, hook, select } = await menu();
    select("unknown");
    expect(hook.result.current.captureRequest).toBe(0);
    expect(fake.terminal.input).not.toHaveBeenCalled();
  });
});

describe("useTerminalKeyboard", () => {
  type KeyboardState = Parameters<
    NonNullable<Parameters<typeof useKeyboardState>[0]>
  >[0];

  function keyboardShown(isVisible: boolean, height = 300) {
    const state: KeyboardState = {
      isVisible,
      height: isVisible ? height : 0,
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

  /** The will-show/will-hide listener the hook registered last. */
  function willEvent(name: "keyboardWillShow" | "keyboardWillHide") {
    const call = present(
      jest
        .mocked(KeyboardEvents.addListener)
        .mock.calls.filter(([event]) => event === name)
        .at(-1),
    );
    return call[1];
  }

  function keyboard(props: { active: boolean; isRunning: boolean }) {
    const focusKeyboard = jest.fn();
    const surface: TerminalSurfaceHandle = { focusKeyboard };
    const surfaceRef = { current: surface };
    const hook = renderHook(
      (current: { active: boolean; isRunning: boolean }) =>
        useTerminalKeyboard({ ...current, surfaceRef }),
      { initialProps: props },
    );
    return { hook, focusKeyboard };
  }

  afterEach(() => {
    keyboardShown(false);
    jest.mocked(KeyboardController.dismiss).mockClear();
  });

  it("shows the key accessory above the keyboard of a running shell", () => {
    keyboardShown(true, 280);
    const { hook } = keyboard({ active: true, isRunning: true });
    expect(hook.result.current).toMatchObject({
      accessoryVisible: true,
      keyboardVisible: true,
      surfaceBottom: 280 + KEY_ACCESSORY_HEIGHT,
    });
  });

  it("shows no accessory without a running shell or keyboard", () => {
    keyboardShown(true, 280);
    const stopped = keyboard({ active: true, isRunning: false });
    expect(stopped.hook.result.current.accessoryVisible).toBe(false);
    expect(stopped.hook.result.current.surfaceBottom).toBe(280);
    keyboardShown(false);
    const hidden = keyboard({ active: true, isRunning: true });
    expect(hidden.hook.result.current).toMatchObject({
      accessoryVisible: false,
      surfaceBottom: 0,
    });
  });

  it("takes no space and dismisses the keyboard while the panel is hidden", () => {
    keyboardShown(true, 280);
    const { hook } = keyboard({ active: true, isRunning: true });
    expect(KeyboardController.dismiss).not.toHaveBeenCalled();
    hook.rerender({ active: false, isRunning: true });
    expect(KeyboardController.dismiss).toHaveBeenCalledTimes(1);
    expect(hook.result.current).toMatchObject({
      accessoryVisible: false,
      surfaceBottom: 0,
    });
  });

  it("hides the accessory on dismiss and brings it back with the keyboard", () => {
    keyboardShown(true, 280);
    const { hook, focusKeyboard } = keyboard({ active: true, isRunning: true });
    act(() => {
      hook.result.current.dismiss();
    });
    expect(hook.result.current.accessoryVisible).toBe(false);
    expect(KeyboardController.dismiss).toHaveBeenCalledTimes(1);
    act(() => {
      hook.result.current.show();
    });
    expect(hook.result.current.accessoryVisible).toBe(true);
    expect(hook.result.current.focusRequest).toBe(1);
    expect(focusKeyboard).toHaveBeenCalledTimes(1);
  });

  it("does not ask for the keyboard without a running shell", () => {
    const { hook, focusKeyboard } = keyboard({
      active: true,
      isRunning: false,
    });
    act(() => {
      hook.result.current.show();
    });
    expect(hook.result.current.focusRequest).toBe(0);
    expect(focusKeyboard).not.toHaveBeenCalled();
  });

  it("forgets a dismissal once the keyboard hid and showed again", () => {
    keyboardShown(true, 280);
    const { hook } = keyboard({ active: true, isRunning: true });
    act(() => {
      hook.result.current.dismiss();
    });
    act(() => {
      willEvent("keyboardWillHide")({
        height: 0,
        duration: 250,
        timestamp: 0,
        target: 1,
        type: "default",
        appearance: "dark",
      });
    });
    act(() => {
      willEvent("keyboardWillShow")({
        height: 280,
        duration: 250,
        timestamp: 0,
        target: 1,
        type: "default",
        appearance: "dark",
      });
    });
    expect(hook.result.current.accessoryVisible).toBe(true);
  });
});

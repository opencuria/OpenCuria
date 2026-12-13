import { act, renderHook } from "@testing-library/react-native";
import {
  KeyboardController,
  useKeyboardState,
} from "react-native-keyboard-controller";
import { DESKTOP_KEYS, KEYBOARD_SENTINEL } from "./desktopKeys";
import { testViewport } from "./desktopViewport.fixtures";
import { PointerMirror } from "./pointerMirror";
import { useDesktopInput } from "./useDesktopInput";
import { NO_MODIFIERS, keyCommand, textCommand } from "./viewerBridge";

interface Options {
  canControl: boolean;
  active: boolean;
  fullscreen: boolean;
}

function renderInput(initial: Partial<Options> = {}) {
  const inject = jest.fn<undefined, [string]>();
  const pointer = new PointerMirror(testViewport(), { x: 10, y: 20 });
  const rendered = renderHook(
    (options: Options) => useDesktopInput({ inject, pointer, ...options }),
    {
      initialProps: {
        canControl: true,
        active: true,
        fullscreen: false,
        ...initial,
      },
    },
  );
  return { inject, pointer, ...rendered };
}

/** A focused or blurred stand-in for the hidden TextInput (its ref is set directly). */
function fakeInput(focused: boolean) {
  const input = {
    isFocused: jest.fn(() => focused),
    focus: jest.fn(),
    blur: jest.fn(),
  };
  return input;
}

function showKeyboardState(isVisible: boolean) {
  jest.mocked(useKeyboardState).mockImplementation(((
    selector?: (state: object) => unknown,
  ) => {
    const state = { height: isVisible ? 300 : 0, isVisible };
    return selector ? selector(state) : state;
  }) as typeof useKeyboardState);
}

beforeEach(() => {
  jest.useFakeTimers();
  showKeyboardState(false);
});
afterEach(() => {
  jest.useRealTimers();
});

describe("useDesktopInput", () => {
  it("types the hidden input's edits with the held modifiers, once", () => {
    const { result, inject } = renderInput();
    act(() => {
      result.current.onAccessoryKey("ctrl");
    });
    expect(result.current.modifiers.has("ctrl")).toBe(true);
    act(() => {
      result.current.onChangeText(`${KEYBOARD_SENTINEL}c`);
    });
    expect(inject).toHaveBeenCalledWith(
      textCommand("c", { ...NO_MODIFIERS, ctrl: true }),
    );
    expect(result.current.modifiers.size).toBe(0);
    act(() => {
      result.current.onChangeText(KEYBOARD_SENTINEL.slice(1));
    });
    expect(inject).toHaveBeenLastCalledWith(keyCommand(DESKTOP_KEYS.backspace));
  });

  it("sends Backspace from an emptied input", () => {
    const { result, inject } = renderInput();
    act(() => {
      result.current.onChangeText("");
    });
    inject.mockClear();
    act(() => {
      result.current.onKeyPress("Backspace");
      result.current.onKeyPress("a");
    });
    expect(inject.mock.calls).toEqual([[keyCommand(DESKTOP_KEYS.backspace)]]);
    // With text left, the edit itself carries the deletion.
    act(() => {
      result.current.onChangeText("ab");
    });
    inject.mockClear();
    act(() => {
      result.current.onKeyPress("Backspace");
    });
    expect(inject).not.toHaveBeenCalled();
  });

  it("drops typed text while only watching", () => {
    const { result, inject } = renderInput({ canControl: false });
    act(() => {
      result.current.onChangeText(`${KEYBOARD_SENTINEL}x`);
      result.current.onAccessoryKey("esc");
    });
    // Accessory keys and Return go through sendKey, which the bar only
    // offers in control; typed text is dropped here.
    expect(inject.mock.calls).toEqual([[keyCommand(DESKTOP_KEYS.escape)]]);
  });

  it("presses accessory keys and ignores unknown ones", () => {
    const { result, inject } = renderInput();
    act(() => {
      result.current.onAccessoryKey("tab");
      result.current.onAccessoryKey("nope");
      result.current.sendKey(DESKTOP_KEYS.enter);
    });
    expect(inject.mock.calls).toEqual([
      [keyCommand(DESKTOP_KEYS.tab)],
      [keyCommand(DESKTOP_KEYS.enter)],
    ]);
  });

  it("starts a fresh input after the keyboard closes", () => {
    const { result, inject } = renderInput();
    act(() => {
      result.current.onChangeText(`${KEYBOARD_SENTINEL}ab`);
    });
    const generation = result.current.inputGeneration;
    act(() => {
      result.current.onInputBlur();
    });
    expect(result.current.inputGeneration).toBe(generation + 1);
    inject.mockClear();
    act(() => {
      result.current.onChangeText(`${KEYBOARD_SENTINEL}c`);
    });
    expect(inject.mock.calls).toEqual([[textCommand("c")]]);
  });

  it("is open only while shown, focused and the keyboard is up", () => {
    showKeyboardState(true);
    const { result, rerender } = renderInput();
    expect(result.current.keyboardOpen).toBe(false);
    act(() => {
      result.current.setInputFocused(true);
    });
    expect(result.current.keyboardOpen).toBe(true);
    rerender({ canControl: true, active: true, fullscreen: true });
    expect(result.current.keyboardOpen).toBe(false);
  });

  it("focuses the input to show the keyboard, again after a system hide", () => {
    const { result } = renderInput();
    const blurred = fakeInput(false);
    Object.assign(result.current.inputRef, { current: blurred });
    act(() => {
      result.current.showKeyboard();
    });
    expect(blurred.focus).toHaveBeenCalledTimes(1);
    const focused = fakeInput(true);
    Object.assign(result.current.inputRef, { current: focused });
    act(() => {
      result.current.showKeyboard();
    });
    expect(focused.blur).toHaveBeenCalledTimes(1);
    expect(focused.focus).not.toHaveBeenCalled();
    act(() => {
      jest.advanceTimersByTime(60);
    });
    expect(focused.focus).toHaveBeenCalledTimes(1);
  });

  it("never opens the keyboard while watching and closes it when hidden", () => {
    const { result, rerender } = renderInput({ canControl: false });
    const blurred = fakeInput(false);
    Object.assign(result.current.inputRef, { current: blurred });
    act(() => {
      result.current.showKeyboard();
    });
    expect(blurred.focus).not.toHaveBeenCalled();
    rerender({ canControl: true, active: false, fullscreen: false });
    expect(blurred.blur).toHaveBeenCalled();
    act(() => {
      result.current.dismissKeyboard();
    });
    expect(KeyboardController.dismiss).toHaveBeenCalled();
  });
});

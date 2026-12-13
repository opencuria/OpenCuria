import { createRef } from "react";
import type { TextInput } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { DesktopKeyControls, DesktopKeyboardInput } from "./DesktopKeyboard";
import { DESKTOP_KEYS, KEYBOARD_SENTINEL } from "./desktopKeys";
import type { useDesktopInput } from "./useDesktopInput";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

type Input = Omit<ReturnType<typeof useDesktopInput>, "inputRef">;

function input(overrides: Partial<Input> = {}): Input {
  return {
    modifiers: new Set(),
    onMove: jest.fn(),
    onScroll: jest.fn(),
    click: jest.fn(),
    setLeftButton: jest.fn(),
    tapAt: jest.fn(),
    sendKey: jest.fn(),
    inputGeneration: 0,
    setInputFocused: jest.fn(),
    keyboard: { height: 0, isVisible: false },
    keyboardOpen: false,
    onChangeText: jest.fn(),
    onKeyPress: jest.fn(),
    onInputBlur: jest.fn(),
    showKeyboard: jest.fn(),
    dismissKeyboard: jest.fn(),
    onAccessoryKey: jest.fn(),
    ...overrides,
  };
}

function renderInput(value: Input, canControl = true) {
  render(
    <ThemeProvider>
      <DesktopKeyboardInput
        input={value}
        inputRef={createRef<TextInput>()}
        canControl={canControl}
      />
    </ThemeProvider>,
  );
  // The input is hidden from accessibility; only the keyboard uses it.
  return screen.getByTestId("desktop-keyboard-input", {
    includeHiddenElements: true,
  });
}

describe("DesktopKeyboardInput", () => {
  it("passes edits, key presses, focus and blur on to the input state", () => {
    const value = input();
    const field = renderInput(value);
    expect(field.props).toMatchObject({ defaultValue: KEYBOARD_SENTINEL });
    fireEvent.changeText(field, "ab");
    fireEvent(field, "keyPress", { nativeEvent: { key: "Backspace" } });
    fireEvent(field, "focus");
    fireEvent(field, "blur");
    expect(value.onChangeText).toHaveBeenCalledWith("ab");
    expect(value.onKeyPress).toHaveBeenCalledWith("Backspace");
    expect(value.setInputFocused).toHaveBeenCalledWith(true);
    expect(value.onInputBlur).toHaveBeenCalledTimes(1);
  });

  it("sends Return as Enter only in control of the desktop", () => {
    const control = input();
    fireEvent(renderInput(control), "submitEditing");
    expect(control.sendKey).toHaveBeenCalledWith(DESKTOP_KEYS.enter);
    screen.unmount();
    const watching = input();
    fireEvent(renderInput(watching, false), "submitEditing");
    expect(watching.sendKey).not.toHaveBeenCalled();
  });
});

describe("DesktopKeyControls", () => {
  function renderControls(value: Input, shown = true) {
    render(
      <ThemeProvider>
        <DesktopKeyControls input={value} shown={shown} bottomInset={0} />
      </ThemeProvider>,
    );
  }

  it("offers a button that opens the keyboard", () => {
    const value = input();
    renderControls(value);
    fireEvent.press(screen.getByTestId("desktop-show-keyboard"));
    expect(value.showKeyboard).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("desktop-accessory")).toBeNull();
  });

  it("shows nothing when hidden or while another keyboard is up", () => {
    renderControls(input(), false);
    expect(screen.toJSON()).toBeNull();
    screen.unmount();
    renderControls(input({ keyboard: { height: 300, isVisible: true } }));
    expect(screen.queryByTestId("desktop-show-keyboard")).toBeNull();
    expect(screen.queryByTestId("desktop-accessory")).toBeNull();
  });

  it("shows the desktop keys above the open keyboard with held modifiers selected", () => {
    const value = input({
      keyboardOpen: true,
      keyboard: { height: 300, isVisible: true },
      modifiers: new Set(["ctrl"]),
    });
    renderControls(value);
    expect(screen.getByTestId("desktop-accessory")).toBeTruthy();
    const ctrl = screen.getByTestId("desktop-key-ctrl");
    expect(ctrl).toBeSelected();
    expect(screen.getByTestId("desktop-key-alt")).not.toBeSelected();
    fireEvent.press(screen.getByTestId("desktop-key-esc"));
    expect(value.onAccessoryKey).toHaveBeenCalledWith("esc");
    fireEvent.press(screen.getByTestId("desktop-dismiss-keyboard"));
    expect(value.dismissKeyboard).toHaveBeenCalledTimes(1);
  });
});

import { SecureField, TextField } from "@expo/ui/swift-ui";
import { fireEvent, render } from "@testing-library/react-native";
import { NativeTextField } from "./NativeTextField";
import type { NativeTextFieldProps } from "./NativeTextField.types";
import {
  type HostElement,
  fireModifierEvent,
  first,
  modifierOf,
  nativeViews,
} from "./testing.fixtures";
import { ThemeProvider } from "./theme";

// The app's tests replace the field; this one renders Expo UI's SwiftUI views.
jest.unmock("./NativeTextField");

/** Whether a component of the given type renders the native view. */
function renderedBy(view: HostElement, component: unknown): boolean {
  for (let node = view.parent; node; node = node.parent)
    if (node.type === component) return true;
  return false;
}

function field(props: Partial<NativeTextFieldProps> = {}) {
  const handlers = {
    onChangeText: jest.fn(),
    onFocus: jest.fn(),
    onSubmitEditing: jest.fn(),
  };
  render(
    <ThemeProvider initialMode="dark">
      <NativeTextField
        label="Name"
        value=""
        testID="field"
        {...handlers}
        {...props}
      />
    </ThemeProvider>,
  );
  const input = first(nativeViews({ testID: props.testID ?? "field" }));
  return {
    ...handlers,
    input,
    modifier: (type: string) => modifierOf(input, type),
  };
}

describe("NativeTextField (iOS)", () => {
  it("is a bordered field named by its label that reports edits, focus and submit", () => {
    const { input, modifier, onChangeText, onFocus, onSubmitEditing } = field({
      placeholder: "Workspace name",
    });
    expect(input).toHaveProp("placeholder", "Workspace name");
    expect(modifier("textFieldStyle")).toMatchObject({
      style: "roundedBorder",
    });
    expect(modifier("frame")).toMatchObject({ minHeight: 44 });
    expect(modifier("accessibilityLabel")).toMatchObject({ label: "Name" });
    expect(modifier("keyboardType")).toMatchObject({ keyboardType: "default" });
    expect(modifier("autocorrectionDisabled")).toBeDefined();
    expect(modifier("textInputAutocapitalization")).toMatchObject({
      autocapitalization: "never",
    });
    expect(modifier("submitLabel")).toMatchObject({ submitLabel: "done" });
    expect(modifier("textContentType")).toBeUndefined();
    expect(renderedBy(input, TextField)).toBe(true);
    expect(renderedBy(input, SecureField)).toBe(false);
    fireEvent(input, "textChange", { nativeEvent: { value: "Box" } });
    expect(onChangeText).toHaveBeenCalledWith("Box");
    fireEvent(input, "focusChange", { nativeEvent: { value: false } });
    expect(onFocus).not.toHaveBeenCalled();
    fireEvent(input, "focusChange", { nativeEvent: { value: true } });
    expect(onFocus).toHaveBeenCalledTimes(1);
    fireModifierEvent(input, "onSubmit", {});
    expect(onSubmitEditing).toHaveBeenCalledTimes(1);
  });

  it("shows its label as the placeholder without a border in a group", () => {
    const { input, modifier } = field({
      grouped: true,
      placeholder: "ignored",
    });
    expect(input).toHaveProp("placeholder", "Name");
    expect(modifier("textFieldStyle")).toMatchObject({ style: "plain" });
    expect(modifier("frame")).toMatchObject({ minHeight: 52 });
  });

  it("autocorrects and capitalizes prose, keeps the given keyboard and return key", () => {
    const { modifier } = field({
      prose: true,
      keyboardType: "url",
      returnKeyType: "go",
      accessibilityLabel: "Your answer",
    });
    expect(modifier("autocorrectionDisabled")).toBeUndefined();
    expect(modifier("textInputAutocapitalization")).toMatchObject({
      autocapitalization: "sentences",
    });
    expect(modifier("keyboardType")).toMatchObject({ keyboardType: "url" });
    expect(modifier("submitLabel")).toMatchObject({ submitLabel: "go" });
    expect(modifier("accessibilityLabel")).toMatchObject({
      label: "Your answer",
    });
  });

  it("hides a password in a secure field that password managers fill", () => {
    const { input, modifier } = field({
      label: "Password",
      secureTextEntry: true,
    });
    expect(modifier("textContentType")).toMatchObject({
      textContentType: "password",
    });
    expect(input).toHaveProp("placeholder", "Password");
    expect(renderedBy(input, SecureField)).toBe(true);
    const { modifier: email } = field({ label: "Email", testID: "email" });
    expect(email("textContentType")).toMatchObject({
      textContentType: "username",
    });
  });

  it("puts a trailing action inside the field", () => {
    const onPress = jest.fn();
    field({
      trailingAction: {
        symbol: "eye",
        label: "Show password",
        onPress,
        testID: "reveal",
      },
    });
    const reveal = first(nativeViews({ testID: "reveal" }));
    expect(modifierOf(reveal, "accessibilityLabel")).toMatchObject({
      label: "Show password",
    });
    expect(nativeViews({ systemName: "eye" })).toHaveLength(1);
    fireEvent(reveal, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });
});

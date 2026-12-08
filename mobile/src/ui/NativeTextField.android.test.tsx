import { fireEvent, render } from "@testing-library/react-native";
import { NativeTextField } from "./NativeTextField";
import type { NativeTextFieldProps } from "./NativeTextField.types";
import { first, modifierOf, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the field; this one renders Expo UI's Compose views.
jest.unmock("./NativeTextField");
jest.mock("./androidIcons", () => ({
  androidIcon: (symbol: string | undefined) =>
    symbol === "eye" ? { uri: "icon:eye" } : null,
}));

const light = getTheme("light");

function field(props: Partial<NativeTextFieldProps> = {}) {
  const handlers = {
    onChangeText: jest.fn(),
    onFocus: jest.fn(),
    onSubmitEditing: jest.fn(),
  };
  render(
    <ThemeProvider initialMode="light">
      <NativeTextField label="Name" value="" {...handlers} {...props} />
    </ThemeProvider>,
  );
  const input = first(nativeViews({ singleLine: true }));
  return { ...handlers, input };
}

describe("NativeTextField (Android)", () => {
  it("is an ink outlined field with its label that reports edits and focus", () => {
    const { input, onChangeText, onFocus } = field();
    expect(input.props).toMatchObject({
      variant: "outlined",
      visualTransformation: "none",
      colors: {
        focusedIndicatorColor: light.text,
        unfocusedIndicatorColor: light.separator,
        focusedContainerColor: "#00000000",
        errorIndicatorColor: light.danger,
      },
      textSelectionColors: {
        handleColor: light.text,
        backgroundColor: light.separator,
      },
      shape: {
        cornerRadii: {
          topStart: 12,
          topEnd: 12,
          bottomStart: 12,
          bottomEnd: 12,
        },
      },
      keyboardOptions: {
        capitalization: "none",
        autoCorrectEnabled: false,
        keyboardType: "text",
        imeAction: "done",
      },
    });
    expect(modifierOf(input, "semantics")).toEqual(
      expect.objectContaining({ contentDescription: "Name" }),
    );
    expect(modifierOf(input, "semantics")).not.toHaveProperty("contentType");
    expect(nativeViews({ slotName: "label" })).toHaveLength(1);
    expect(nativeViews({ text: "Name" })).toHaveLength(1);
    expect(nativeViews({ slotName: "placeholder" })).toHaveLength(0);
    fireEvent(input, "valueChange", { nativeEvent: { text: "Box" } });
    expect(onChangeText).toHaveBeenCalledWith("Box");
    fireEvent(input, "focusChanged", { nativeEvent: { value: false } });
    expect(onFocus).not.toHaveBeenCalled();
    fireEvent(input, "focusChanged", { nativeEvent: { value: true } });
    expect(onFocus).toHaveBeenCalledTimes(1);
  });

  it("submits from the keyboard's done, next and go actions", () => {
    const { input, onSubmitEditing } = field({ returnKeyType: "next" });
    expect(prop(input, "keyboardOptions")).toMatchObject({ imeAction: "next" });
    for (const action of ["done", "next", "go"])
      fireEvent(input, "keyboardAction", {
        nativeEvent: { action, value: "" },
      });
    expect(onSubmitEditing).toHaveBeenCalledTimes(3);
  });

  it("has no keyboard actions without a submit handler", () => {
    render(
      <ThemeProvider initialMode="light">
        <NativeTextField label="Name" value="" onChangeText={jest.fn()} />
      </ThemeProvider>,
    );
    expect(
      prop(first(nativeViews({ singleLine: true })), "onKeyboardAction"),
    ).toBeUndefined();
  });

  it("masks a password, which autofill recognizes", () => {
    const { input } = field({ label: "Password", secureTextEntry: true });
    expect(input.props).toMatchObject({
      visualTransformation: "password",
      keyboardOptions: { keyboardType: "password" },
    });
    expect(modifierOf(input, "semantics")).toMatchObject({
      contentType: "password",
    });
  });

  it("autocorrects and capitalizes prose and maps the keyboard type", () => {
    const { input } = field({
      prose: true,
      keyboardType: "email-address",
      placeholder: "you@example.com",
      accessibilityLabel: "Work email",
    });
    expect(prop(input, "keyboardOptions")).toMatchObject({
      capitalization: "sentences",
      autoCorrectEnabled: true,
      keyboardType: "email",
    });
    expect(modifierOf(input, "semantics")).toMatchObject({
      contentDescription: "Work email",
    });
    expect(nativeViews({ text: "you@example.com" })).toHaveLength(1);
  });

  it("shows a trailing action with a bundled icon, and none without one", () => {
    const onPress = jest.fn();
    field({
      trailingAction: { symbol: "eye", label: "Show password", onPress },
    });
    const reveal = first(
      nativeViews({
        modifiers: [
          { $type: "semantics", contentDescription: "Show password" },
        ],
      }),
    );
    fireEvent(reveal, "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
    expect(first(nativeViews({ size: 24 }))).toHaveProp("source", {
      uri: "icon:eye",
    });
  });

  it("drops a trailing action whose symbol has no bundled icon", () => {
    field({
      trailingAction: {
        symbol: "sparkles",
        label: "Magic",
        onPress: jest.fn(),
      },
    });
    expect(nativeViews({ slotName: "trailingIcon" })).toHaveLength(0);
  });
});

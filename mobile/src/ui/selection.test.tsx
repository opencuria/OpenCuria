import { fireEvent, render } from "@testing-library/react-native";
import { NativeOption, NativeSegmentedPicker, OPTION_ROW } from "./selection";
import type { NativeOptionProps } from "./selection.types";
import {
  first,
  modifierOf,
  nativeViews,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace these controls; this one renders Expo UI's views.
jest.unmock("./selection");

const dark = getTheme("dark");

function wrap(element: React.ReactElement) {
  render(<ThemeProvider initialMode="dark">{element}</ThemeProvider>);
}

describe("NativeSegmentedPicker (iOS)", () => {
  function picker(value = "chat") {
    const onChange = jest.fn();
    wrap(
      <NativeSegmentedPicker
        label="Mode"
        value={value}
        testID="mode"
        options={[
          { value: "chat", label: "Chat" },
          { value: "plan", label: "Plan", accessibilityLabel: "Plan mode" },
        ]}
        onChange={onChange}
      />,
    );
    return { onChange, view: first(nativeViews({ testID: "mode" })) };
  }

  it("shows the choices as segments with the current one selected", () => {
    const { view } = picker();
    expect(view.props).toMatchObject({ label: "Mode", selection: "chat" });
    expect(modifierOf(view, "pickerStyle")).toMatchObject({
      style: "segmented",
    });
    const segments = viewsWithModifier("tag");
    expect(segments.map((segment) => modifierOf(segment, "tag"))).toEqual([
      expect.objectContaining({ tag: "chat" }),
      expect.objectContaining({ tag: "plan" }),
    ]);
    expect(
      modifierOf(first(nativeViews({ text: "Plan" })), "accessibilityLabel"),
    ).toMatchObject({
      label: "Plan mode",
    });
    expect(
      modifierOf(first(nativeViews({ text: "Chat" })), "accessibilityLabel"),
    ).toBeUndefined();
  });

  it("reports a new choice and ignores the current one", () => {
    const { view, onChange } = picker();
    fireEvent(view, "selectionChange", { nativeEvent: { selection: "chat" } });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent(view, "selectionChange", { nativeEvent: { selection: "plan" } });
    expect(onChange).toHaveBeenCalledWith("plan");
  });
});

describe("NativeOption (iOS)", () => {
  function option(props: Partial<NativeOptionProps> = {}) {
    const onPress = jest.fn();
    wrap(
      <NativeOption
        label="Nightly"
        selected={false}
        onPress={onPress}
        {...props}
      />,
    );
    const button = first(viewsWithModifier("buttonStyle"));
    return {
      onPress,
      button,
      symbol: first(viewsWithModifier("accessibilityHidden")),
    };
  }

  it("is a whole-row target with an empty circle and the label", () => {
    const { button, symbol, onPress } = option();
    expect(modifierOf(button, "buttonStyle")).toMatchObject({
      style: "borderless",
    });
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Nightly",
    });
    expect(modifierOf(button, "accessibilityAddTraits")).toMatchObject({
      traits: [],
    });
    expect(symbol).toHaveProp("systemName", "circle");
    expect(modifierOf(symbol, "foregroundStyle")).toMatchObject({
      style: { color: dark.subtleText },
    });
    expect(nativeViews({ text: "Nightly" })).toHaveLength(1);
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("fills the circle with the ink when picked and speaks it as selected", () => {
    const { button, symbol } = option({
      selected: true,
      description: "At 2:00",
    });
    expect(symbol).toHaveProp("systemName", "checkmark.circle.fill");
    expect(modifierOf(symbol, "foregroundStyle")).toMatchObject({
      style: { color: dark.primary },
    });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Nightly, At 2:00",
    });
    expect(modifierOf(button, "accessibilityAddTraits")).toMatchObject({
      traits: ["isSelected"],
    });
    expect(nativeViews({ text: "At 2:00" })).toHaveLength(1);
  });

  it("uses squares for multiple choice and disables the row", () => {
    const { button, symbol } = option({
      multiple: true,
      selected: true,
      disabled: true,
    });
    expect(symbol).toHaveProp("systemName", "checkmark.square.fill");
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: true });
    const { symbol: empty } = option({ multiple: true });
    expect(empty).toHaveProp("systemName", "square");
  });

  it("publishes the row geometry other rows line up with", () => {
    expect(OPTION_ROW).toEqual({
      inset: 14,
      indicator: 22,
      gap: 12,
      minHeight: 48,
      fontSize: 17,
      lineHeight: 22,
    });
  });
});

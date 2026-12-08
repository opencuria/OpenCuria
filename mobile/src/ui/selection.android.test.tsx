import { render } from "@testing-library/react-native";
import { NativeOption, NativeSegmentedPicker, OPTION_ROW } from "./selection";
import type { NativeOptionProps } from "./selection.types";
import {
  fireComposeModifierEvent,
  first,
  modifierOf,
  nativeViews,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace these controls; this one renders Expo UI's views.
jest.unmock("./selection");

const light = getTheme("light");

function wrap(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

describe("NativeSegmentedPicker (Android)", () => {
  function picker() {
    const onChange = jest.fn();
    wrap(
      <NativeSegmentedPicker
        label="Mode"
        value="chat"
        testID="mode"
        options={[
          { value: "chat", label: "Chat" },
          { value: "plan", label: "Plan", accessibilityLabel: "Plan mode" },
        ]}
        onChange={onChange}
      />,
    );
    return { onChange, segments: viewsWithModifier("selectable") };
  }

  it("draws a group of radio segments with the chosen one raised", () => {
    const { segments } = picker();
    const group = first(viewsWithModifier("selectableGroup"));
    expect(modifierOf(group, "testID")).toMatchObject({ testID: "mode" });
    expect(modifierOf(group, "background")).toMatchObject({
      color: light.controlFill,
    });
    expect(
      segments.map((segment) => modifierOf(segment, "selectable")),
    ).toEqual([
      expect.objectContaining({ selected: true, role: "radioButton" }),
      expect.objectContaining({ selected: false, role: "radioButton" }),
    ]);
    const [chat, plan] = segments;
    expect(chat && modifierOf(chat, "background")).toMatchObject({
      color: light.raised,
    });
    expect(chat && modifierOf(chat, "dropShadow")).toBeDefined();
    expect(plan && modifierOf(plan, "background")).toMatchObject({
      color: "#00000000",
    });
    expect(plan && modifierOf(plan, "dropShadow")).toBeUndefined();
    expect(plan && modifierOf(plan, "semantics")).toMatchObject({
      contentDescription: "Plan mode",
    });
    expect(first(nativeViews({ text: "Chat" })).props).toMatchObject({
      color: light.text,
      fontWeight: "600",
    });
    expect(first(nativeViews({ text: "Plan" })).props).toMatchObject({
      color: light.mutedText,
      fontWeight: "500",
    });
  });

  it("reports a new choice and ignores the current one", () => {
    const { segments, onChange } = picker();
    const [chat, plan] = segments;
    if (!chat || !plan) throw new Error("Two segments expected.");
    fireComposeModifierEvent(chat, "selectable");
    expect(onChange).not.toHaveBeenCalled();
    fireComposeModifierEvent(plan, "selectable");
    expect(onChange).toHaveBeenCalledWith("plan");
  });
});

describe("NativeOption (Android)", () => {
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
    return { onPress, row: first(viewsWithModifier("semantics")) };
  }

  it("is a selectable row with a radio button beside its label", () => {
    const { row, onPress } = option({ description: "At 2:00" });
    expect(modifierOf(row, "semantics")).toMatchObject({
      contentDescription: "Nightly, At 2:00",
    });
    expect(modifierOf(row, "selectable")).toMatchObject({
      selected: false,
      role: "radioButton",
    });
    expect(modifierOf(row, "padding")).toMatchObject({
      start: 16,
      top: 12,
      end: 16,
      bottom: 12,
    });
    expect(first(nativeViews({ selected: false })).props).toMatchObject({
      enabled: true,
      colors: {
        selectedColor: light.primary,
        unselectedColor: light.mutedText,
      },
    });
    expect(first(nativeViews({ text: "Nightly" }))).toHaveProp(
      "color",
      light.text,
    );
    expect(nativeViews({ text: "At 2:00" })).toHaveLength(1);
    fireComposeModifierEvent(row, "selectable");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("toggles a checkbox for multiple choice", () => {
    const { row, onPress } = option({ multiple: true, selected: true });
    expect(modifierOf(row, "toggleable")).toMatchObject({
      value: true,
      role: "checkbox",
    });
    expect(modifierOf(row, "selectable")).toBeUndefined();
    expect(first(nativeViews({ value: true })).props).toMatchObject({
      enabled: true,
      colors: {
        checkedColor: light.primary,
        checkmarkColor: light.primaryForeground,
      },
    });
    fireComposeModifierEvent(row, "toggleable");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("is not a target while disabled and dims its label", () => {
    const { row } = option({ disabled: true, selected: true });
    expect(modifierOf(row, "selectable")).toBeUndefined();
    expect(modifierOf(row, "toggleable")).toBeUndefined();
    expect(first(nativeViews({ selected: true }))).toHaveProp("enabled", false);
    expect(first(nativeViews({ text: "Nightly" }))).toHaveProp(
      "color",
      light.subtleText,
    );
    expect(OPTION_ROW).toMatchObject({
      inset: 16,
      indicator: 24,
      minHeight: 48,
      lineHeight: 24,
    });
  });
});

import { fireEvent, render } from "@testing-library/react-native";
import type {
  NativeFormSegmentedRow,
  NativeFormStepperRow,
  NativeFormToggleRow,
} from "../NativeForm.types";
import {
  describedAs,
  fireComposeModifierEvent,
  first,
  modifierOf,
  nativeViews,
  prop,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import { SegmentedRow, StepperRow, ToggleRow } from "./controlRows.android";
import { sampleRow } from "./rowKinds.fixtures";

type Fixtures = typeof import("../testing.fixtures");

// Icons named by their symbol, so a test can tell which one is drawn.
jest.mock("../androidIcons", () =>
  jest.requireActual<Fixtures>("../testing.fixtures").namedAndroidIcons(),
);

const dark = getTheme("dark");

function show(element: React.ReactElement) {
  render(<ThemeProvider initialMode="dark">{element}</ThemeProvider>);
}

describe("ToggleRow (Android)", () => {
  function toggle(row: Partial<NativeFormToggleRow> = {}) {
    const onChange = jest.fn<undefined, [boolean]>();
    show(<ToggleRow row={{ ...sampleRow("toggle"), onChange, ...row }} />);
    return {
      onChange,
      row: first(
        describedAs(row.subtitle ? `Notify, ${row.subtitle}` : "Notify"),
      ),
      toggle: first(nativeViews({ onCheckedChange: expect.any(Function) })),
    };
  }

  it("flips from the whole row or the switch, in ink", () => {
    const { onChange, row, toggle: control } = toggle();
    expect(modifierOf(row, "testID")).toMatchObject({ testID: "toggle" });
    expect(control.props).toMatchObject({
      value: true,
      enabled: true,
      colors: {
        checkedTrackColor: dark.primary,
        uncheckedTrackColor: dark.controlFill,
      },
    });
    fireComposeModifierEvent(row, "clickable");
    expect(onChange).toHaveBeenLastCalledWith(false);
    fireEvent(control, "checkedChange", { nativeEvent: { value: false } });
    expect(onChange).toHaveBeenCalledTimes(2);
    expect(first(nativeViews({ text: "Notify" }))).toHaveProp(
      "color",
      dark.text,
    );
  });

  it("turns an off switch on from the row", () => {
    const { onChange, row } = toggle({ value: false });
    fireComposeModifierEvent(row, "clickable");
    expect(onChange).toHaveBeenCalledWith(true);
  });

  it("explains itself below the label in its tone, led by its icon", () => {
    const { row } = toggle({
      subtitle: "Only failures",
      subtitleTone: "warning",
      symbol: "bell",
    });
    expect(modifierOf(row, "semantics")).toMatchObject({
      contentDescription: "Notify, Only failures",
    });
    expect(first(nativeViews({ text: "Only failures" }))).toHaveProp(
      "color",
      dark.warning,
    );
    expect(prop(first(nativeViews({ size: 24 })), "source")).toEqual({
      uri: "icon:bell",
    });
  });

  it("neither flips nor takes a click while disabled", () => {
    const { row, toggle: control } = toggle({ disabled: true });
    expect(modifierOf(row, "clickable")).toBeUndefined();
    expect(control).toHaveProp("enabled", false);
    expect(first(nativeViews({ text: "Notify" }))).toHaveProp(
      "color",
      dark.subtleText,
    );
  });
});

describe("StepperRow (Android)", () => {
  function stepper(row: Partial<NativeFormStepperRow> = {}) {
    const onChange = jest.fn<undefined, [number]>();
    show(
      <StepperRow
        row={{
          ...sampleRow("stepper"),
          value: 4,
          step: 3,
          format: (value) => `${String(value)} CPUs`,
          onChange,
          ...row,
        }}
      />,
    );
    return {
      onChange,
      down: first(describedAs("Decrease CPUs")),
      up: first(describedAs("Increase CPUs")),
    };
  }

  it("steps within its bounds and shows the formatted value", () => {
    const { onChange, down, up } = stepper();
    expect(describedAs("CPUs, 4 CPUs")).toHaveLength(1);
    expect(first(nativeViews({ text: "4 CPUs" }))).toHaveProp(
      "color",
      dark.mutedText,
    );
    expect(up.props).toMatchObject({
      enabled: true,
      colors: { containerColor: dark.controlFill, contentColor: dark.text },
    });
    fireEvent(up, "buttonPressed");
    fireEvent(down, "buttonPressed");
    expect(onChange.mock.calls).toEqual([[7], [1]]);
    expect(
      nativeViews({ size: 20 }).map((icon) => prop(icon, "source")),
    ).toEqual([{ uri: "icon:minus" }, { uri: "icon:plus" }]);
  });

  it("caps a step at the maximum and the minimum", () => {
    const { onChange, down, up } = stepper({ value: 7, min: 2 });
    fireEvent(up, "buttonPressed");
    expect(onChange).toHaveBeenLastCalledWith(8);
    fireEvent(down, "buttonPressed");
    expect(onChange).toHaveBeenLastCalledWith(4);
    expect(onChange).toHaveBeenCalledTimes(2);
    const low = stepper({ value: 3, min: 2 });
    fireEvent(low.down, "buttonPressed");
    expect(low.onChange).toHaveBeenCalledWith(2);
  });

  it("disables the step that would leave the bounds", () => {
    expect(stepper({ value: 8 }).up).toHaveProp("enabled", false);
    expect(stepper({ value: 1 }).down).toHaveProp("enabled", false);
    expect(stepper({ value: 1 }).up).toHaveProp("enabled", true);
  });

  it("disables both steps and quiets its label with the row", () => {
    const { down, up } = stepper({ disabled: true });
    expect([down, up].map((button) => prop(button, "enabled"))).toEqual([
      false,
      false,
    ]);
    expect(first(nativeViews({ text: "CPUs" }))).toHaveProp(
      "color",
      dark.subtleText,
    );
  });
});

describe("SegmentedRow (Android)", () => {
  function segmented(row: Partial<NativeFormSegmentedRow> = {}) {
    const onChange = jest.fn<undefined, [string]>();
    show(
      <SegmentedRow row={{ ...sampleRow("segmented"), onChange, ...row }} />,
    );
    return { onChange, track: first(viewsWithModifier("selectableGroup")) };
  }

  it("places the segments inside the row's padding and reports a new one", () => {
    const { onChange, track } = segmented();
    expect(
      modifierOf(first(viewsWithModifier("padding")), "padding"),
    ).toMatchObject({ start: 16, top: 10, end: 16, bottom: 10 });
    expect(modifierOf(track, "testID")).toMatchObject({ testID: "segmented" });
    const week = viewsWithModifier("selectable")[1];
    if (!week) throw new Error("Two segments expected.");
    fireComposeModifierEvent(week, "selectable");
    expect(onChange).toHaveBeenCalledWith("week");
  });

  it("passes its test id and disables the segments with the row", () => {
    const { track } = segmented({ testID: "repeat", disabled: true });
    expect(modifierOf(track, "testID")).toMatchObject({ testID: "repeat" });
    expect(viewsWithModifier("selectable")).toHaveLength(0);
  });
});

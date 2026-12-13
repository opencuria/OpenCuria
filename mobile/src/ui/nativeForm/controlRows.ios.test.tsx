import { fireEvent, render, screen } from "@testing-library/react-native";
import { listRowBackground } from "@expo/ui/swift-ui/modifiers";
import type {
  NativeFormPickerRow,
  NativeFormSegmentedRow,
  NativeFormStepperRow,
  NativeFormToggleRow,
} from "../NativeForm.types";
import { switchOnColor } from "../statusColors";
import { first, modifierOf, nativeViews } from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import {
  PickerRow,
  SegmentedRow,
  StepperRow,
  ToggleRow,
} from "./controlRows.ios";
import { sampleRow } from "./rowKinds.fixtures";

const dark = getTheme("dark");
const SURFACE = [listRowBackground("#123456")];

type HostElement = ReturnType<typeof nativeViews>[number];

function show(element: React.ReactElement) {
  render(<ThemeProvider initialMode="dark">{element}</ThemeProvider>);
}

function ink(view: HostElement): unknown {
  return modifierOf(view, "foregroundStyle")?.["style"];
}

function disabledOf(view: HostElement): unknown {
  return modifierOf(view, "disabled")?.["disabled"];
}

describe("ToggleRow (iOS)", () => {
  function toggle(row: Partial<NativeFormToggleRow> = {}) {
    const sample = { ...sampleRow("toggle"), ...row };
    show(<ToggleRow row={sample} surface={SURFACE} />);
    return {
      onChange: sample.onChange,
      view: screen.getByTestId(sample.testID ?? "toggle"),
    };
  }

  it("switches in a knob-safe tint and reports the new value", () => {
    const { onChange, view } = toggle();
    expect(view).toHaveProp("isOn", true);
    expect(modifierOf(view, "tint")).toMatchObject({
      tint: { color: switchOnColor(dark) },
    });
    expect(disabledOf(view)).toBe(false);
    expect(modifierOf(view, "accessibilityLabel")).toMatchObject({
      label: "Notify",
    });
    expect(modifierOf(view, "listRowBackground")).toMatchObject({
      color: "#123456",
    });
    fireEvent(view, "isOnChange", { nativeEvent: { isOn: false } });
    expect(onChange).toHaveBeenCalledWith(false);
  });

  it("explains itself below the label in the subtitle's tone, led by its symbol", () => {
    const { view } = toggle({
      testID: "notify",
      subtitle: "Only failures",
      subtitleTone: "warning",
      symbol: "bell",
      disabled: true,
    });
    expect(disabledOf(view)).toBe(true);
    expect(modifierOf(view, "accessibilityLabel")).toMatchObject({
      label: "Notify, Only failures",
    });
    expect(ink(first(nativeViews({ text: "Only failures" })))).toMatchObject({
      color: dark.warning,
    });
    expect(nativeViews({ systemName: "bell" })).toHaveLength(1);
  });

  it("mutes a subtitle without a tone and has no symbol column without one", () => {
    toggle({ subtitle: "Daily" });
    expect(ink(first(nativeViews({ text: "Daily" })))).toMatchObject({
      color: dark.mutedText,
    });
    expect(ink(first(nativeViews({ text: "Notify" })))).toMatchObject({
      color: dark.text,
    });
    expect(nativeViews({ systemName: expect.any(String) })).toHaveLength(0);
  });
});

describe("PickerRow (iOS)", () => {
  function picker(row: Partial<NativeFormPickerRow> = {}) {
    const sample: NativeFormPickerRow = {
      ...sampleRow("picker"),
      groups: [
        {
          options: [
            { value: "fast", label: "Fast" },
            { value: "old", label: "Old", disabled: true },
          ],
        },
        { title: "Local", options: [{ value: "llama", label: "Llama" }] },
      ],
      ...row,
    };
    show(<PickerRow row={sample} surface={SURFACE} />);
    return { onChange: sample.onChange, view: screen.getByTestId("picker") };
  }

  it("opens a menu of tagged options in titled sections", () => {
    const { view } = picker();
    expect(view.props).toMatchObject({ selection: "fast", label: "Model" });
    expect(modifierOf(view, "pickerStyle")).toMatchObject({ style: "menu" });
    expect(modifierOf(view, "tint")).toMatchObject({
      tint: { color: dark.primary },
    });
    expect(modifierOf(view, "accessibilityLabel")).toMatchObject({
      label: "Model",
    });
    expect(nativeViews({ title: "Local" })).toHaveLength(1);
    const old = first(nativeViews({ text: "Old" }));
    expect(modifierOf(old, "tag")).toMatchObject({ tag: "old" });
    expect(disabledOf(old)).toBe(true);
    expect(disabledOf(first(nativeViews({ text: "Fast" })))).toBe(false);
  });

  it("takes only an enabled option of its groups", () => {
    const { view, onChange } = picker();
    fireEvent(view, "selectionChange", { nativeEvent: { selection: "old" } });
    fireEvent(view, "selectionChange", { nativeEvent: { selection: "gone" } });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent(view, "selectionChange", { nativeEvent: { selection: "llama" } });
    expect(onChange).toHaveBeenCalledWith("llama");
  });

  it("leads its label with a symbol and is disabled with the row", () => {
    const { view } = picker({ symbol: "cpu", disabled: true });
    expect(disabledOf(view)).toBe(true);
    expect(nativeViews({ systemName: "cpu" })).toHaveLength(1);
    expect(ink(first(nativeViews({ text: "Model" })))).toMatchObject({
      color: dark.text,
    });
  });
});

describe("StepperRow (iOS)", () => {
  function stepper(row: Partial<NativeFormStepperRow> = {}) {
    const onChange = jest.fn<undefined, [number]>();
    const sample: NativeFormStepperRow = {
      ...sampleRow("stepper"),
      value: 4,
      step: 2,
      format: (value) => `${String(value)} CPUs`,
      onChange,
      ...row,
    };
    show(<StepperRow row={sample} surface={SURFACE} />);
    return { onChange, view: first(nativeViews({ step: 2 })) };
  }

  it("shows the formatted value and keeps a step within its bounds", () => {
    const { view, onChange } = stepper();
    expect(nativeViews({ text: "4 CPUs" })).toHaveLength(1);
    expect(view.props).toMatchObject({ value: 4, min: 1, max: 8 });
    expect(modifierOf(view, "accessibilityLabel")).toMatchObject({
      label: "CPUs, 4 CPUs",
    });
    expect(disabledOf(view)).toBe(false);
    fireEvent(view, "valueChange", { nativeEvent: { value: 6 } });
    fireEvent(view, "valueChange", { nativeEvent: { value: 10 } });
    fireEvent(view, "valueChange", { nativeEvent: { value: -1 } });
    expect(onChange.mock.calls).toEqual([[6], [8], [1]]);
  });

  it("is disabled with the row", () => {
    const { view } = stepper({ disabled: true });
    expect(disabledOf(view)).toBe(true);
  });
});

describe("SegmentedRow (iOS)", () => {
  function segmented(row: Partial<NativeFormSegmentedRow> = {}) {
    const sample = { ...sampleRow("segmented"), ...row };
    show(<SegmentedRow row={sample} surface={SURFACE} />);
    return { onChange: sample.onChange, view: screen.getByTestId("segmented") };
  }

  it("is a segmented picker that reports another segment only", () => {
    const { view, onChange } = segmented();
    expect(modifierOf(view, "pickerStyle")).toMatchObject({
      style: "segmented",
    });
    expect(modifierOf(view, "labelsHidden")).toBeDefined();
    expect(
      modifierOf(first(nativeViews({ text: "Week" })), "tag"),
    ).toMatchObject({
      tag: "week",
    });
    fireEvent(view, "selectionChange", { nativeEvent: { selection: "day" } });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent(view, "selectionChange", { nativeEvent: { selection: "week" } });
    expect(onChange).toHaveBeenCalledWith("week");
  });

  it("is disabled with the row", () => {
    const { view } = segmented({ disabled: true });
    expect(disabledOf(view)).toBe(true);
  });
});

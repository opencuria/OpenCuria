import { act, fireEvent, render } from "@testing-library/react-native";
import type {
  NativeFormDateRow,
  NativeFormPickerRow,
  NativeFormTextRow,
  NativeFormValueRow,
  NativeFormWeekdaysRow,
} from "../NativeForm.types";
import {
  describedAs,
  fireComposeModifierEvent,
  first,
  modifierOf,
  modifiersOf,
  nativeViews,
  prop,
  recordNativeStateWrites,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import { formatWallClock, uses24HourClock, wallClockDate } from "../wallClock";
import {
  DateRow,
  NavigationRow,
  PickerRow,
  TextRow,
  WeekdaysRow,
} from "./fieldRows.android";
import { sampleRow } from "./rowKinds.fixtures";

type Fixtures = typeof import("../testing.fixtures");

// Icons named by their symbol, so a test can tell which one is drawn.
jest.mock("../androidIcons", () =>
  jest.requireActual<Fixtures>("../testing.fixtures").namedAndroidIcons(),
);

const light = getTheme("light");

type HostElement = ReturnType<typeof nativeViews>[number];

function show(element: React.ReactElement) {
  return render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

function text(value: string): HostElement {
  return first(nativeViews({ text: value }));
}

function iconSources(): unknown[] {
  return nativeViews({ inheritTint: true }).map((icon) => prop(icon, "source"));
}

describe("TextRow (Android)", () => {
  function field(row: Partial<NativeFormTextRow> = {}) {
    const onChange = jest.fn<undefined, [string]>();
    const element = (value: string) => (
      <ThemeProvider initialMode="light">
        <TextRow row={{ ...sampleRow("text"), onChange, ...row, value }} />
      </ThemeProvider>
    );
    const view = render(element(row.value ?? "Box"));
    return {
      onChange,
      input: () => first(nativeViews({ onValueChange: expect.any(Function) })),
      setValue: (value: string) => {
        view.rerender(element(value));
      },
    };
  }

  it("is a one-line ink outlined field labelled inside its outline", () => {
    const { input } = field();
    expect(input().props).toMatchObject({
      enabled: true,
      singleLine: true,
      visualTransformation: "none",
      keyboardOptions: {
        capitalization: "none",
        autoCorrectEnabled: false,
        keyboardType: "text",
        imeAction: "done",
      },
      textSelectionColors: { handleColor: light.text },
    });
    expect(prop(input(), "colors")).toMatchObject({
      focusedIndicatorColor: light.text,
      unfocusedIndicatorColor: light.separator,
    });
    expect(prop(input(), "textStyle")).toBeUndefined();
    expect(prop(input(), "minLines")).toBeUndefined();
    expect(prop(input(), "autoFocus")).toBeUndefined();
    expect(modifiersOf(input())).toEqual([
      { $type: "fillMaxWidth" },
      { $type: "padding", start: 16, top: 8, end: 16, bottom: 14 },
      { $type: "testID", testID: "text" },
      { $type: "semantics", contentDescription: "Name" },
    ]);
    expect(nativeViews({ slotName: "label" })).toHaveLength(1);
    expect(nativeViews({ slotName: "placeholder" })).toHaveLength(0);
    expect(text("Name")).toBeTruthy();
  });

  it.each([
    ["url", "uri"],
    ["email", "email"],
    ["number", "number"],
  ] as const)("opens the %s keyboard", (keyboard, keyboardType) => {
    const { input } = field({ keyboard });
    expect(prop(input(), "keyboardOptions")).toMatchObject({ keyboardType });
  });

  it("writes prose with autocorrection and sentence case, new lines on enter", () => {
    const { input } = field({
      prose: true,
      multiline: true,
      placeholder: "What to do",
    });
    expect(input().props).toMatchObject({
      singleLine: false,
      minLines: 2,
      maxLines: 6,
      keyboardOptions: {
        capitalization: "sentences",
        autoCorrectEnabled: true,
        imeAction: "default",
      },
    });
    expect(nativeViews({ slotName: "placeholder" })).toHaveLength(1);
    expect(text("What to do")).toBeTruthy();
  });

  it("grows a code field between its own bounds in a monospaced font", () => {
    const { input } = field({
      multiline: true,
      monospace: true,
      lines: [3, 9],
    });
    expect(input().props).toMatchObject({
      minLines: 3,
      maxLines: 9,
      textStyle: { fontFamily: "monospace" },
      keyboardOptions: { imeAction: "done" },
    });
  });

  it("masks a secret, submits on done and can be disabled", () => {
    const onSubmit = jest.fn();
    const { input } = field({
      secure: true,
      keyboard: "url",
      onSubmit,
      autoFocus: true,
      disabled: true,
    });
    expect(input().props).toMatchObject({
      enabled: false,
      autoFocus: true,
      visualTransformation: "password",
      keyboardOptions: { keyboardType: "password" },
    });
    fireEvent(input(), "keyboardAction", {
      nativeEvent: { action: "done", value: "x" },
    });
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("reports edits without writing them back, and takes outside values", () => {
    const writes = recordNativeStateWrites();
    const { input, onChange, setValue } = field();
    fireEvent(input(), "valueChange", { nativeEvent: { text: "Box 2" } });
    expect(onChange).toHaveBeenCalledWith("Box 2");
    setValue("Box 2");
    expect(writes()).toEqual([]);
    setValue("");
    expect(writes()).toEqual([""]);
  });
});

describe("PickerRow (Android)", () => {
  function picker(row: Partial<NativeFormPickerRow> = {}) {
    const onChange = jest.fn<undefined, [string]>();
    show(
      <PickerRow
        row={{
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
          onChange,
          ...row,
        }}
      />,
    );
    return {
      onChange,
      menu: () =>
        first(nativeViews({ onDismissRequest: expect.any(Function) })),
      trigger: () =>
        first(
          nativeViews({
            colors: expect.objectContaining({ containerColor: "#00000000" }),
          }),
        ),
    };
  }

  it("shows the chosen option and opens the menu of options from the row", () => {
    const { menu, trigger } = picker({ symbol: "server.rack" });
    expect(menu()).toHaveProp("expanded", false);
    expect(modifierOf(trigger(), "semantics")).toMatchObject({
      contentDescription: "Model, Fast",
    });
    expect(
      nativeViews({ text: "Fast" }).map((view) => prop(view, "color")),
    ).toContain(light.mutedText);
    expect(iconSources()).toEqual(
      expect.arrayContaining([
        { uri: "icon:server.rack" },
        { uri: "icon:checkmark" },
      ]),
    );
    fireComposeModifierEvent(trigger(), "clickable");
    expect(menu()).toHaveProp("expanded", true);
  });

  it("lists group titles as disabled headings and marks the chosen option", () => {
    picker();
    const entries = nativeViews({
      enabled: expect.any(Boolean),
      elementColors: expect.anything(),
    });
    expect(
      entries.map((entry) => [
        prop(entry, "enabled"),
        prop(entry, "onItemPressed") !== undefined,
      ]),
    ).toEqual([
      [true, true],
      [false, true],
      [false, false],
      [true, true],
    ]);
    expect(prop(entries[2] ?? first(entries), "elementColors")).toEqual({
      disabledTextColor: light.mutedText,
    });
    expect(
      nativeViews({ typography: "labelLarge" }).map((view) => [
        prop(view, "text"),
        prop(view, "fontWeight"),
      ]),
    ).toEqual([
      ["Fast", "600"],
      ["Old", "400"],
      ["Llama", "400"],
    ]);
    expect(nativeViews({ slotName: "trailingIcon" })).toHaveLength(1);
  });

  it("closes and reports the chosen option", () => {
    const { onChange, menu, trigger } = picker();
    fireComposeModifierEvent(trigger(), "clickable");
    const llama = nativeViews({ onItemPressed: expect.any(Function) }).at(-1);
    if (!llama) throw new Error("Options expected.");
    fireEvent(llama, "itemPressed");
    expect(onChange).toHaveBeenCalledWith("llama");
    expect(menu()).toHaveProp("expanded", false);
  });

  it("closes when dismissed and says Choose without a chosen option", () => {
    const { onChange, menu, trigger } = picker({ value: "gone" });
    expect(modifierOf(trigger(), "semantics")).toMatchObject({
      contentDescription: "Model, ",
    });
    expect(nativeViews({ text: "Choose" })).toHaveLength(1);
    fireComposeModifierEvent(trigger(), "clickable");
    act(() => {
      fireEvent(menu(), "dismissRequest");
    });
    expect(menu()).toHaveProp("expanded", false);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("does not open while disabled", () => {
    const { trigger } = picker({ disabled: true });
    expect(modifierOf(trigger(), "clickable")).toBeUndefined();
    expect(text("Model")).toHaveProp("color", light.subtleText);
  });
});

describe("NavigationRow (Android)", () => {
  function navigation(row: Partial<Omit<NativeFormValueRow, "onPress">> = {}) {
    const onPress = jest.fn();
    show(<NavigationRow row={{ ...sampleRow("value"), ...row, onPress }} />);
    return { onPress, row: first(describedAs("Region, Frankfurt")) };
  }

  it("opens its choice from the row, value below the label, chevron trailing", () => {
    const { onPress, row } = navigation({ tone: "success" });
    expect(modifierOf(row, "testID")).toMatchObject({ testID: "value" });
    expect(text("Frankfurt")).toHaveProp("color", light.success);
    expect(iconSources()).toEqual([{ uri: "icon:chevron.right" }]);
    fireComposeModifierEvent(row, "clickable");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("does not open while disabled", () => {
    const { row } = navigation({ disabled: true });
    expect(modifierOf(row, "clickable")).toBeUndefined();
    expect(text("Region")).toHaveProp("color", light.subtleText);
    expect(text("Frankfurt")).toHaveProp("color", light.mutedText);
  });
});

describe("WeekdaysRow (Android)", () => {
  function weekdays(row: Partial<NativeFormWeekdaysRow> = {}) {
    const onChange = jest.fn<undefined, [number[]]>();
    show(
      <WeekdaysRow
        row={{ ...sampleRow("weekdays"), value: [0, 4], onChange, ...row }}
      />,
    );
    return onChange;
  }

  function day(name: string): HostElement {
    return first(describedAs(name));
  }

  it("fills the chosen days with ink and toggles a day in order", () => {
    const onChange = weekdays({ summary: "2 days" });
    expect(text("2 days")).toHaveProp("color", light.mutedText);
    expect(text("Days")).toHaveProp("color", light.text);
    const monday = day("Monday");
    expect(modifierOf(monday, "toggleable")).toMatchObject({
      value: true,
      role: "checkbox",
    });
    expect(modifierOf(monday, "background")).toMatchObject({
      color: light.primary,
    });
    expect(modifierOf(monday, "testID")).toMatchObject({
      testID: "weekdays-0",
    });
    expect(modifierOf(day("Tuesday"), "background")).toMatchObject({
      color: light.controlFill,
    });
    expect(text("M")).toHaveProp("color", light.primaryForeground);
    expect(text("W")).toHaveProp("color", light.text);
    fireComposeModifierEvent(day("Wednesday"), "toggleable");
    expect(onChange).toHaveBeenLastCalledWith([0, 2, 4]);
    fireComposeModifierEvent(monday, "toggleable");
    expect(onChange).toHaveBeenLastCalledWith([4]);
  });

  it("takes no toggles and quiets the label and unchosen days while disabled", () => {
    weekdays({ disabled: true, testID: "days" });
    expect(modifierOf(day("Sunday"), "toggleable")).toBeUndefined();
    expect(modifierOf(day("Sunday"), "testID")).toMatchObject({
      testID: "days-6",
    });
    expect(text("Days")).toHaveProp("color", light.subtleText);
    expect(text("W")).toHaveProp("color", light.subtleText);
    expect(text("M")).toHaveProp("color", light.primaryForeground);
    expect(nativeViews({ text: "2 days" })).toHaveLength(0);
  });
});

describe("DateRow (Android)", () => {
  function date(row: Partial<NativeFormDateRow> = {}) {
    const onChange = jest.fn<undefined, [string]>();
    const sample = { ...sampleRow("date"), onChange, ...row };
    show(<DateRow row={sample} />);
    const shown = formatWallClock(sample.mode, sample.value);
    return {
      onChange,
      shown,
      row: () => first(describedAs(`Run at, ${shown}`)),
      dialog: () => nativeViews({ onDateSelected: expect.any(Function) }),
    };
  }

  it("shows the time and picks another one in the system dialog", () => {
    const { onChange, row, dialog, shown } = date();
    expect(text(shown).props).toMatchObject({
      color: light.text,
      typography: "titleMedium",
    });
    expect(dialog()).toHaveLength(0);
    fireComposeModifierEvent(row(), "clickable");
    expect(first(dialog()).props).toMatchObject({
      initialDate: wallClockDate("time", "09:30").getTime(),
      is24Hour: uses24HourClock(),
      color: light.primary,
      elementColors: { selectedDayContainerColor: light.primary },
    });
    fireEvent(first(dialog()), "dateSelected", {
      nativeEvent: { date: new Date(2000, 0, 1, 18, 5).getTime() },
    });
    expect(onChange).toHaveBeenCalledWith("18:05");
    expect(dialog()).toHaveLength(0);
  });

  it("closes without a change when the same time is chosen or the dialog is dismissed", () => {
    const { onChange, row, dialog } = date();
    fireComposeModifierEvent(row(), "clickable");
    fireEvent(first(dialog()), "dateSelected", {
      nativeEvent: { date: new Date(2000, 0, 1, 9, 30).getTime() },
    });
    expect(dialog()).toHaveLength(0);
    fireComposeModifierEvent(row(), "clickable");
    fireEvent(first(dialog()), "dismissRequest");
    expect(dialog()).toHaveLength(0);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("picks a day as a UTC midnight from the earliest selectable one", () => {
    const { onChange, row, dialog } = date({
      mode: "date",
      value: "2026-12-08",
      minimumDate: "2026-12-01",
    });
    fireComposeModifierEvent(row(), "clickable");
    expect(first(dialog()).props).toMatchObject({
      initialDate: Date.parse("2026-12-08T00:00:00Z"),
      selectableDates: { start: Date.parse("2026-12-01T00:00:00Z") },
      showVariantToggle: false,
    });
    fireEvent(first(dialog()), "dateSelected", {
      nativeEvent: { date: Date.parse("2026-12-24T00:00:00Z") },
    });
    expect(onChange).toHaveBeenCalledWith("2026-12-24");
  });

  it("offers every day without a minimum", () => {
    const { row, dialog } = date({ mode: "date", value: "2026-12-08" });
    fireComposeModifierEvent(row(), "clickable");
    expect(prop(first(dialog()), "selectableDates")).toBeNull();
  });

  it("removes a listed entry from its × button", () => {
    const onRemove = jest.fn();
    date({ onRemove });
    const remove = first(describedAs("Remove Run at"));
    expect(remove).toHaveProp("enabled", true);
    expect(modifierOf(remove, "testID")).toMatchObject({
      testID: "date-remove",
    });
    expect(iconSources()).toEqual([{ uri: "icon:xmark" }]);
    fireEvent(remove, "buttonPressed");
    expect(onRemove).toHaveBeenCalledTimes(1);
  });

  it("neither opens nor removes while disabled", () => {
    const { row, shown } = date({ onRemove: jest.fn(), disabled: true });
    expect(modifierOf(row(), "clickable")).toBeUndefined();
    expect(text(shown)).toHaveProp("color", light.subtleText);
    expect(first(describedAs("Remove Run at"))).toHaveProp("enabled", false);
  });

  it("has no × button for a single entry", () => {
    date();
    expect(describedAs("Remove Run at")).toHaveLength(0);
  });
});

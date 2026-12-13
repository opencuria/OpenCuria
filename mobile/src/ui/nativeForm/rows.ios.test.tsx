import { fireEvent, render, screen } from "@testing-library/react-native";
import { listRowBackground } from "@expo/ui/swift-ui/modifiers";
import type {
  NativeFormCardRow,
  NativeFormDateRow,
  NativeFormLinkRow,
  NativeFormTextRow,
  NativeFormWeekdaysRow,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
import {
  fireModifierEvent,
  first,
  modifierOf,
  nativeViews,
  prop,
  recordNativeStateWrites,
  spokenAs,
  viewsRenderedBy,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import {
  CardRow,
  DateRow,
  LinkRow,
  ProfileRow,
  TextRow,
  WeekdaysRow,
} from "./rows.ios";
import { sampleRow } from "./rowKinds.fixtures";
import { ProgressView } from "@expo/ui/swift-ui";

const light = getTheme("light");
const dark = getTheme("dark");
const SURFACE = [listRowBackground("#123456")];

type HostElement = ReturnType<typeof nativeViews>[number];

function ink(view: HostElement): unknown {
  return modifierOf(view, "foregroundStyle")?.["style"];
}

function disabledOf(view: HostElement): unknown {
  return modifierOf(view, "disabled")?.["disabled"];
}

describe("TextRow (iOS)", () => {
  function field(row: Partial<NativeFormTextRow> = {}) {
    const onChange = jest.fn<undefined, [string]>();
    const element = (value: string) => (
      <ThemeProvider initialMode="light">
        <TextRow
          row={{ ...sampleRow("text"), onChange, ...row, value }}
          surface={SURFACE}
        />
      </ThemeProvider>
    );
    const view = render(element(row.value ?? "Box"));
    return {
      onChange,
      input: () => screen.getByTestId(row.testID ?? "text"),
      setValue: (value: string) => {
        view.rerender(element(value));
      },
    };
  }

  it("is a one-line field named by its label that submits with Done", () => {
    const onSubmit = jest.fn();
    const { input } = field({ onSubmit });
    expect(input().props).toMatchObject({
      placeholder: "Name",
      axis: "horizontal",
    });
    expect(prop(input(), "autoFocus")).toBeUndefined();
    expect(modifierOf(input(), "accessibilityLabel")).toMatchObject({
      label: "Name",
    });
    expect(disabledOf(input())).toBe(false);
    expect(modifierOf(input(), "keyboardType")).toMatchObject({
      keyboardType: "default",
    });
    expect(modifierOf(input(), "autocorrectionDisabled")).toMatchObject({
      disabled: true,
    });
    expect(modifierOf(input(), "textInputAutocapitalization")).toMatchObject({
      autocapitalization: "never",
    });
    expect(modifierOf(input(), "font")).toBeUndefined();
    expect(modifierOf(input(), "lineLimit")).toBeUndefined();
    expect(modifierOf(input(), "submitLabel")).toMatchObject({
      submitLabel: "done",
    });
    expect(modifierOf(input(), "listRowBackground")).toBeDefined();
    fireModifierEvent(input(), "onSubmit", {});
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["url", "url"],
    ["email", "email-address"],
    ["number", "numeric"],
  ] as const)("opens the %s keyboard", (keyboard, keyboardType) => {
    const { input } = field({ keyboard });
    expect(modifierOf(input(), "keyboardType")).toMatchObject({ keyboardType });
  });

  it("writes prose with autocorrection and sentence case, new lines on return", () => {
    const { input } = field({
      prose: true,
      multiline: true,
      placeholder: "What to do",
    });
    expect(input().props).toMatchObject({
      placeholder: "What to do",
      axis: "vertical",
    });
    expect(modifierOf(input(), "autocorrectionDisabled")).toMatchObject({
      disabled: false,
    });
    expect(modifierOf(input(), "textInputAutocapitalization")).toMatchObject({
      autocapitalization: "sentences",
    });
    expect(modifierOf(input(), "submitLabel")).toBeUndefined();
    expect(modifierOf(input(), "onSubmit")).toBeUndefined();
    expect(modifierOf(input(), "lineLimit")).toMatchObject({ min: 2, max: 6 });
  });

  it("grows a code field between its own line bounds in a monospaced font", () => {
    const { input } = field({
      multiline: true,
      monospace: true,
      lines: [3, 9],
    });
    expect(modifierOf(input(), "font")).toMatchObject({ design: "monospaced" });
    expect(modifierOf(input(), "lineLimit")).toMatchObject({ min: 3, max: 9 });
    expect(modifierOf(input(), "submitLabel")).toBeDefined();
  });

  it("masks a secret in a secure field that submits too", () => {
    const onSubmit = jest.fn();
    const { input } = field({
      secure: true,
      prose: true,
      multiline: true,
      onSubmit,
      autoFocus: true,
      disabled: true,
    });
    expect(input()).toHaveProp("autoFocus", true);
    expect(prop(input(), "axis")).toBeUndefined();
    expect(modifierOf(input(), "keyboardType")).toBeUndefined();
    expect(disabledOf(input())).toBe(true);
    expect(modifierOf(input(), "listRowBackground")).toBeDefined();
    fireModifierEvent(input(), "onSubmit", {});
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("reports edits and takes a new value from outside", () => {
    const writes = recordNativeStateWrites();
    const { input, onChange, setValue } = field();
    fireEvent(input(), "textChange", { nativeEvent: { value: "Box 2" } });
    expect(onChange).toHaveBeenCalledWith("Box 2");
    setValue("Box 2");
    expect(writes()).toEqual([]);
    setValue("");
    expect(writes()).toEqual([""]);
  });
});

describe("LinkRow (iOS)", () => {
  function link(row: Partial<NativeFormLinkRow> = {}) {
    render(
      <ThemeProvider initialMode="light">
        <LinkRow row={{ ...sampleRow("link"), ...row }} surface={SURFACE} />
      </ThemeProvider>,
    );
    return screen.getByTestId(row.testID ?? "link");
  }

  it("pushes its route, spoken with its texts", () => {
    const view = link({ subtitle: "3 accounts", value: "Fast", symbol: "cpu" });
    expect(view).toHaveProp("value", "models");
    expect(modifierOf(view, "accessibilityLabel")).toMatchObject({
      label: "Models, 3 accounts, Fast",
    });
    expect(disabledOf(view)).toBe(false);
    expect(modifierOf(view, "listRowBackground")).toBeDefined();
    expect(nativeViews({ systemName: "cpu" })).toHaveLength(1);
    expect(ink(first(nativeViews({ text: "3 accounts" })))).toMatchObject({
      color: light.mutedText,
    });
    expect(ink(first(nativeViews({ text: "Fast" })))).toMatchObject({
      color: light.mutedText,
    });
    expect(viewsRenderedBy(ProgressView)).toHaveLength(0);
  });

  it("colors its texts by tone, spins while busy and can be disabled", () => {
    const view = link({
      subtitle: "Signed out",
      subtitleTone: "danger",
      value: "Admin",
      valueTone: "default",
      busy: true,
      disabled: true,
      testID: "account",
    });
    expect(disabledOf(view)).toBe(true);
    expect(ink(first(nativeViews({ text: "Signed out" })))).toMatchObject({
      color: light.danger,
    });
    expect(ink(first(nativeViews({ text: "Admin" })))).toMatchObject({
      color: light.text,
    });
    expect(viewsRenderedBy(ProgressView)).toHaveLength(1);
  });

  it("shows only its title without the optional texts", () => {
    const view = link();
    expect(modifierOf(view, "accessibilityLabel")).toMatchObject({
      label: "Models",
    });
    expect(nativeViews({ text: expect.any(String) })).toHaveLength(1);
  });
});

describe("ProfileRow (iOS)", () => {
  it("centers the initials on a neutral circle above the name, on the canvas", () => {
    render(
      <ThemeProvider initialMode="light">
        <ProfileRow
          row={{ ...sampleRow("profile"), subtitle: "ada@example.com" }}
        />
      </ThemeProvider>,
    );
    const row = first(spokenAs("Ada Lovelace, ada@example.com"));
    expect(modifierOf(row, "listRowBackground")).toMatchObject({
      color: "#00000000",
    });
    const initials = first(nativeViews({ text: "AL" }));
    expect(modifierOf(initials, "frame")).toMatchObject({
      width: 88,
      height: 88,
    });
    expect(modifierOf(initials, "background")).toMatchObject({
      style: { color: light.card },
      shape: "circle",
    });
    expect(ink(first(nativeViews({ text: "ada@example.com" })))).toMatchObject({
      color: light.mutedText,
    });
  });

  it("speaks only the name without a subtitle", () => {
    render(
      <ThemeProvider initialMode="light">
        <ProfileRow row={sampleRow("profile")} />
      </ThemeProvider>,
    );
    expect(spokenAs("Ada Lovelace")).toHaveLength(1);
    expect(nativeViews({ text: expect.any(String) })).toHaveLength(2);
  });
});

describe("CardRow (iOS)", () => {
  function card(row: Partial<NativeFormCardRow> = {}) {
    const sample = { ...sampleRow("card"), ...row };
    render(
      <ThemeProvider initialMode="light">
        <CardRow row={sample} surface={SURFACE} />
      </ThemeProvider>,
    );
    return { sample, view: screen.getByTestId(sample.testID ?? "card") };
  }

  it("runs its ink capsule action", () => {
    const { sample, view } = card({ subtitle: "Organization" });
    expect(prop(view, "onButtonPress")).toEqual(expect.any(Function));
    expect(modifierOf(view, "buttonStyle")).toMatchObject({
      style: "borderedProminent",
    });
    expect(modifierOf(view, "buttonBorderShape")).toMatchObject({
      shape: "capsule",
    });
    expect(modifierOf(view, "accessibilityLabel")).toMatchObject({
      label: "Switch",
    });
    expect(disabledOf(view)).toBe(false);
    expect(ink(first(nativeViews({ text: "Switch" })))).toMatchObject({
      color: light.primaryForeground,
    });
    expect(ink(first(nativeViews({ text: "Organization" })))).toMatchObject({
      color: light.mutedText,
    });
    expect(nativeViews({ name: "label" })).toHaveLength(0);
    fireEvent(view, "buttonPress");
    expect(sample.onAction).toHaveBeenCalledTimes(1);
  });

  it("dims a disabled capsule's label", () => {
    const { view } = card({ disabled: true });
    expect(disabledOf(view)).toBe(true);
    expect(ink(first(nativeViews({ text: "Switch" })))).toBeUndefined();
  });

  it("opens a menu of choices with the current one checked when it has no action", () => {
    const onSelect = jest.fn();
    const { view } = card({
      onAction: undefined,
      actions: [
        { id: "acme", title: "Acme", selected: true },
        { id: "beta", title: "Beta" },
      ],
      onSelect,
    });
    expect(modifierOf(view, "menuStyle")).toMatchObject({ style: "button" });
    expect(modifierOf(view, "buttonStyle")).toMatchObject({
      style: "borderedProminent",
    });
    expect(first(nativeViews({ label: "Acme" }))).toHaveProp(
      "systemImage",
      "checkmark",
    );
    fireEvent(first(nativeViews({ label: "Beta" })), "buttonPress");
    expect(onSelect).toHaveBeenCalledWith("beta");
  });

  it("is a capsule without a menu when it has neither action nor choices", () => {
    const { view } = card({ onAction: undefined, actions: [] });
    expect(modifierOf(view, "menuStyle")).toBeUndefined();
    expect(modifierOf(view, "buttonStyle")).toMatchObject({
      style: "borderedProminent",
    });
    expect(prop(view, "onButtonPress")).toBeUndefined();
  });
});

describe("WeekdaysRow (iOS)", () => {
  function weekdays(row: Partial<NativeFormWeekdaysRow> = {}) {
    const sample = { ...sampleRow("weekdays"), value: [0, 4], ...row };
    render(
      <ThemeProvider initialMode="light">
        <WeekdaysRow row={sample} surface={SURFACE} />
      </ThemeProvider>,
    );
    return sample.onChange;
  }

  it("fills the chosen days with ink and toggles a day in order", () => {
    const onChange = weekdays({ summary: "2 days" });
    expect(nativeViews({ text: "2 days" })).toHaveLength(1);
    const monday = screen.getByTestId("weekdays-0");
    expect(modifierOf(monday, "accessibilityLabel")).toMatchObject({
      label: "Monday",
    });
    expect(modifierOf(monday, "accessibilityAddTraits")).toMatchObject({
      traits: ["isSelected"],
    });
    expect(
      modifierOf(screen.getByTestId("weekdays-1"), "accessibilityAddTraits"),
    ).toMatchObject({
      traits: [],
    });
    const [mondayLabel, tuesdayLabel] = nativeViews({ text: "M" }).concat(
      nativeViews({ text: "T" }),
    );
    expect(mondayLabel && modifierOf(mondayLabel, "background")).toMatchObject({
      style: { color: light.primary },
    });
    expect(mondayLabel && ink(mondayLabel)).toMatchObject({
      color: light.primaryForeground,
    });
    expect(
      tuesdayLabel && modifierOf(tuesdayLabel, "background"),
    ).toMatchObject({
      style: { color: light.controlFill },
    });
    fireEvent(screen.getByTestId("weekdays-2"), "buttonPress");
    expect(onChange).toHaveBeenLastCalledWith([0, 2, 4]);
    fireEvent(monday, "buttonPress");
    expect(onChange).toHaveBeenLastCalledWith([4]);
  });

  it("disables every day with the row and names them by the row's test id", () => {
    weekdays({ disabled: true, testID: "days" });
    expect(disabledOf(screen.getByTestId("days-6"))).toBe(true);
    expect(nativeViews({ text: "2 days" })).toHaveLength(0);
  });
});

describe("DateRow (iOS)", () => {
  function date(
    row: Partial<NativeFormDateRow> = {},
    scheme: "light" | "dark" = "light",
  ) {
    const sample = { ...sampleRow("date"), ...row };
    render(
      <ThemeProvider initialMode={scheme}>
        <DateRow row={sample} surface={SURFACE} />
      </ThemeProvider>,
    );
    return {
      onChange: sample.onChange,
      picker: screen.getByTestId(sample.testID ?? "date"),
    };
  }

  it("picks a time on the card and reports only a new one", () => {
    const { picker, onChange } = date();
    expect(picker.props).toMatchObject({
      title: "Run at",
      displayedComponents: ["hourAndMinute"],
      selection: new Date(2000, 0, 1, 9, 30).toISOString(),
    });
    expect(prop(picker, "range")).toBeUndefined();
    expect(modifierOf(picker, "tint")).toMatchObject({
      tint: { color: light.primary },
    });
    expect(modifierOf(picker, "listRowBackground")).toBeDefined();
    fireEvent(picker, "dateChange", {
      nativeEvent: { date: new Date(2000, 0, 1, 9, 30).toISOString() },
    });
    expect(onChange).not.toHaveBeenCalled();
    fireEvent(picker, "dateChange", {
      nativeEvent: { date: new Date(2000, 0, 1, 18, 5).toISOString() },
    });
    expect(onChange).toHaveBeenCalledWith("18:05");
  });

  it("picks a day from the earliest selectable one, gray-tinted in dark mode", () => {
    const { picker, onChange } = date(
      { mode: "date", value: "2026-12-08", minimumDate: "2026-12-01" },
      "dark",
    );
    expect(picker.props).toMatchObject({
      displayedComponents: ["date"],
      range: { start: new Date(2026, 11, 1, 12, 0).toISOString() },
    });
    expect(modifierOf(picker, "tint")).toMatchObject({
      tint: { color: "#8E8E93" },
    });
    expect(dark.scheme).toBe("dark");
    fireEvent(picker, "dateChange", {
      nativeEvent: { date: new Date(2026, 11, 24, 12, 0).toISOString() },
    });
    expect(onChange).toHaveBeenCalledWith("2026-12-24");
  });

  it("removes a listed entry with a red minus beside the picker", () => {
    const onRemove = jest.fn();
    const { picker } = date({ onRemove, disabled: true });
    expect(modifierOf(picker, "listRowBackground")).toBeUndefined();
    expect(disabledOf(picker)).toBe(true);
    const remove = screen.getByTestId("date-remove");
    expect(modifierOf(remove, "accessibilityLabel")).toMatchObject({
      label: "Remove Run at",
    });
    expect(disabledOf(remove)).toBe(true);
    expect(
      ink(first(nativeViews({ systemName: "minus.circle.fill" }))),
    ).toMatchObject({ color: statusColor("critical", light) });
    const row = first(viewsWithModifier("listRowBackground"));
    expect(row.findAll((node) => node === remove)).toHaveLength(1);
    fireEvent(remove, "buttonPress");
    expect(onRemove).toHaveBeenCalledTimes(1);
  });
});

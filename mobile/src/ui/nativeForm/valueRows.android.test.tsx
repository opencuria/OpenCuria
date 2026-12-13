import { render } from "@testing-library/react-native";
import type {
  NativeFormButtonRow,
  NativeFormGaugeRow,
  NativeFormNoteRow,
  NativeFormValueRow,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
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
import { sampleRow } from "./rowKinds.fixtures";
import { ButtonRow, GaugeRow, NoteRow, ValueRow } from "./valueRows.android";

type Fixtures = typeof import("../testing.fixtures");

// Icons named by their symbol, so a test can tell which one is drawn.
jest.mock("../androidIcons", () =>
  jest.requireActual<Fixtures>("../testing.fixtures").namedAndroidIcons(),
);

const light = getTheme("light");

type HostElement = ReturnType<typeof nativeViews>[number];

function show(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

function text(value: string): HostElement {
  return first(nativeViews({ text: value }));
}

function iconSources(): unknown[] {
  return nativeViews({ inheritTint: true }).map((icon) => prop(icon, "source"));
}

function spinners(): HostElement[] {
  return nativeViews({ trackColor: "#00000000" });
}

describe("ValueRow (Android)", () => {
  function value(row: Partial<NativeFormValueRow> = {}) {
    show(<ValueRow row={{ ...sampleRow("value"), ...row }} />);
    return first(
      viewsWithModifier("testID").filter(
        (view) => prop(view, "colors") !== undefined,
      ),
    );
  }

  it("shows a muted value trailing its label", () => {
    const row = value({ symbol: "server.rack" });
    expect(modifierOf(row, "testID")).toMatchObject({ testID: "value" });
    expect(modifierOf(row, "semantics")).toBeUndefined();
    expect(modifierOf(row, "clickable")).toBeUndefined();
    expect(nativeViews({ slotName: "trailingContent" })).toHaveLength(1);
    expect(text("Frankfurt").props).toMatchObject({
      color: light.mutedText,
      maxLines: 2,
    });
    expect(iconSources()).toEqual([{ uri: "icon:server.rack" }]);
  });

  it("colors the value by its tone", () => {
    value({ tone: "danger" });
    expect(text("Frankfurt")).toHaveProp("color", light.danger);
  });

  it("puts a long value below its label, spoken together", () => {
    const row = value({ stacked: true, value: "ada@example.com" });
    expect(modifierOf(row, "semantics")).toMatchObject({
      contentDescription: "Region, ada@example.com",
    });
    expect(nativeViews({ slotName: "supportingContent" })).toHaveLength(1);
    expect(text("ada@example.com").props).toMatchObject({
      color: light.mutedText,
      fontFamily: undefined,
    });
  });

  it("sets a code-like value in ink and a monospaced font, or in its tone", () => {
    value({ monospace: true, value: "sk-123" });
    expect(text("sk-123").props).toMatchObject({
      color: light.text,
      fontFamily: "monospace",
    });
    value({ monospace: true, value: "expired", tone: "warning" });
    expect(text("expired")).toHaveProp("color", light.warning);
  });

  it("opens the choice behind a value with an action, also when stacked", () => {
    const onPress = jest.fn();
    const row = value({ onPress, stacked: true });
    expect(modifierOf(row, "semantics")).toMatchObject({
      contentDescription: "Region, Frankfurt",
    });
    expect(iconSources()).toEqual([{ uri: "icon:chevron.right" }]);
    fireComposeModifierEvent(row, "clickable");
    expect(onPress).toHaveBeenCalledTimes(1);
  });
});

describe("GaugeRow (Android)", () => {
  function gauge(row: Partial<NativeFormGaugeRow> = {}) {
    show(<GaugeRow row={{ ...sampleRow("gauge"), ...row }} />);
    return first(nativeViews({ trackColor: light.controlFill }));
  }

  it("fills an ink bar on a neutral track with a muted value label", () => {
    const bar = gauge();
    expect(bar.props).toMatchObject({ progress: 0.5, color: light.primary });
    expect(describedAs("Disk, 50 GB")).toHaveLength(1);
    expect(text("50 GB")).toHaveProp("color", light.mutedText);
  });

  it.each([
    [1.4, 1],
    [-0.2, 0],
  ])("limits %p to %p", (share, shown) => {
    expect(gauge({ value: share })).toHaveProp("progress", shown);
  });

  it("turns to the status colors near and at the limit", () => {
    expect(gauge({ tone: "warning" })).toHaveProp(
      "color",
      statusColor("attention", light),
    );
    expect(text("50 GB")).toHaveProp("color", light.warning);
    expect(gauge({ tone: "danger" })).toHaveProp(
      "color",
      statusColor("critical", light),
    );
  });

  it("keeps a default-toned value label muted", () => {
    gauge({ tone: "default" });
    expect(text("50 GB")).toHaveProp("color", light.mutedText);
  });
});

describe("ButtonRow (Android)", () => {
  function button(row: Partial<NativeFormButtonRow> = {}) {
    const sample = { ...sampleRow("button"), ...row };
    show(<ButtonRow row={sample} />);
    return { onPress: sample.onPress, row: first(describedAs("Restart")) };
  }

  it("runs its action from the whole row, in ink with its icon", () => {
    const { onPress, row } = button({
      symbol: "arrow.clockwise",
      testID: "restart",
    });
    expect(modifierOf(row, "testID")).toMatchObject({ testID: "restart" });
    expect(text("Restart")).toHaveProp("color", light.text);
    expect(first(nativeViews({ size: 22 })).props).toMatchObject({
      tint: light.text,
      source: { uri: "icon:arrow.clockwise" },
    });
    expect(spinners()).toHaveLength(0);
    fireComposeModifierEvent(row, "clickable");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("is red when destructive and has no icon without a bundled one", () => {
    button({ destructive: true, symbol: "hare" });
    expect(text("Restart")).toHaveProp("color", light.danger);
    expect(nativeViews({ slotName: "leadingContent" })).toHaveLength(0);
  });

  it("is quiet and takes no click while disabled", () => {
    const { row } = button({ disabled: true, destructive: true });
    expect(modifierOf(row, "clickable")).toBeUndefined();
    expect(text("Restart")).toHaveProp("color", light.subtleText);
  });

  it("spins and takes no second click while busy", () => {
    const { row } = button({ busy: true });
    expect(modifierOf(row, "clickable")).toBeUndefined();
    expect(spinners()).toHaveLength(1);
  });
});

describe("NoteRow (Android)", () => {
  function note(row: Partial<NativeFormNoteRow> = {}) {
    show(<NoteRow row={{ ...sampleRow("note"), ...row }} />);
    return text("Changes apply on the next start.");
  }

  it("is small muted text aligned to the top", () => {
    const shown = note();
    expect(shown.props).toMatchObject({
      color: light.mutedText,
      typography: "bodySmall",
    });
    expect(nativeViews({ verticalAlignment: "top" })).toHaveLength(1);
    expect(iconSources()).toEqual([]);
  });

  it("leads with its icon in its tone", () => {
    const shown = note({ symbol: "exclamationmark.triangle", tone: "warning" });
    expect(shown).toHaveProp("color", light.warning);
    expect(first(nativeViews({ size: 16 })).props).toMatchObject({
      tint: light.warning,
      source: { uri: "icon:exclamationmark.triangle" },
    });
  });

  it("leads with a centered small spinner while loading", () => {
    note({ busy: true, symbol: "exclamationmark.triangle" });
    expect(iconSources()).toEqual([]);
    expect(modifierOf(first(spinners()), "size")).toMatchObject({ width: 16 });
    expect(nativeViews({ verticalAlignment: "center" })).toHaveLength(1);
  });

  it("has no glyph for a symbol without a bundled icon", () => {
    note({ symbol: "hare" });
    expect(iconSources()).toEqual([]);
  });
});

import { fireEvent, render, screen } from "@testing-library/react-native";
import { ProgressView } from "@expo/ui/swift-ui";
import { listRowBackground } from "@expo/ui/swift-ui/modifiers";
import type {
  NativeFormButtonRow,
  NativeFormGaugeRow,
  NativeFormNoteRow,
  NativeFormValueRow,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
import {
  first,
  modifierOf,
  nativeViews,
  prop,
  spokenAs,
  viewsRenderedBy,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import { sampleRow } from "./rowKinds.fixtures";
import { ButtonRow, GaugeRow, NoteRow, ValueRow } from "./valueRows.ios";

const light = getTheme("light");
const SURFACE = [listRowBackground("#123456")];

type HostElement = ReturnType<typeof nativeViews>[number];

function show(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

function ink(view: HostElement): unknown {
  return modifierOf(view, "foregroundStyle")?.["style"];
}

function text(value: string): HostElement {
  return first(nativeViews({ text: value }));
}

describe("ValueRow (iOS)", () => {
  function value(row: Partial<NativeFormValueRow> = {}) {
    show(
      <ValueRow row={{ ...sampleRow("value"), ...row }} surface={SURFACE} />,
    );
  }

  it("shows a muted value trailing its label, spoken together", () => {
    value();
    const row = first(spokenAs("Region, Frankfurt"));
    expect(modifierOf(row, "listRowBackground")).toBeDefined();
    expect(ink(text("Frankfurt"))).toMatchObject({ color: light.mutedText });
    expect(modifierOf(text("Frankfurt"), "lineLimit")).toMatchObject({
      limit: 2,
    });
    expect(ink(text("Region"))).toMatchObject({ color: light.text });
    expect(viewsWithModifier("textSelection")).toHaveLength(0);
    expect(nativeViews({ systemName: "chevron.right" })).toHaveLength(0);
  });

  it("colors the value by its tone and leads the label with a symbol", () => {
    value({ tone: "success", symbol: "globe" });
    expect(ink(text("Frankfurt"))).toMatchObject({ color: light.success });
    expect(nativeViews({ systemName: "globe" })).toHaveLength(1);
  });

  it("stacks a long value below its label, selectable", () => {
    value({ stacked: true, value: "ada@example.com" });
    const row = first(spokenAs("Region, ada@example.com"));
    expect(modifierOf(row, "listRowBackground")).toBeDefined();
    const shown = text("ada@example.com");
    expect(modifierOf(shown, "textSelection")).toBeDefined();
    expect(modifierOf(shown, "font")).toMatchObject({ textStyle: "body" });
    expect(ink(shown)).toMatchObject({ color: light.mutedText });
  });

  it("sets a code-like value in ink and a monospaced font", () => {
    value({ monospace: true, value: "sk-123" });
    const shown = text("sk-123");
    expect(modifierOf(shown, "font")).toMatchObject({
      textStyle: "callout",
      design: "monospaced",
    });
    expect(ink(shown)).toMatchObject({ color: light.text });
  });

  it("keeps a stacked value's own tone", () => {
    value({ monospace: true, tone: "danger", value: "expired" });
    expect(ink(text("expired"))).toMatchObject({ color: light.danger });
  });

  it("opens more detail from a value with an action", () => {
    const onPress = jest.fn();
    value({ onPress, tone: "default" });
    const button = screen.getByTestId("value");
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Region, Frankfurt",
    });
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(button, "listRowBackground")).toBeDefined();
    expect(ink(text("Frankfurt"))).toMatchObject({ color: light.text });
    expect(nativeViews({ systemName: "chevron.right" })).toHaveLength(1);
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("disables a value's action with the row; a stacked value has none", () => {
    value({ onPress: jest.fn(), disabled: true, testID: "region" });
    expect(modifierOf(screen.getByTestId("region"), "disabled")).toMatchObject({
      disabled: true,
    });
    screen.unmount();
    value({ onPress: jest.fn(), stacked: true });
    expect(screen.queryByTestId("value")).toBeNull();
    expect(nativeViews({ systemName: "chevron.right" })).toHaveLength(0);
  });
});

describe("GaugeRow (iOS)", () => {
  function gauge(row: Partial<NativeFormGaugeRow> = {}) {
    show(
      <GaugeRow row={{ ...sampleRow("gauge"), ...row }} surface={SURFACE} />,
    );
    return first(viewsWithModifier("gaugeStyle"));
  }

  it("fills a linear capacity meter in ink with a muted value label", () => {
    const meter = gauge();
    expect(meter).toHaveProp("value", 0.5);
    expect(modifierOf(meter, "gaugeStyle")).toMatchObject({
      style: "linearCapacity",
    });
    expect(modifierOf(meter, "tint")).toMatchObject({
      tint: { color: light.primary },
    });
    expect(modifierOf(meter, "accessibilityLabel")).toMatchObject({
      label: "Disk, 50 GB",
    });
    expect(ink(text("50 GB"))).toMatchObject({ color: light.mutedText });
    expect(viewsWithModifier("listRowBackground")).toHaveLength(1);
  });

  it.each([
    [1.4, 1],
    [-0.2, 0],
  ])("limits %p to %p", (share, shown) => {
    expect(gauge({ value: share })).toHaveProp("value", shown);
  });

  it("turns to the status colors near and at the limit", () => {
    const warning = gauge({ tone: "warning" });
    expect(modifierOf(warning, "tint")).toMatchObject({
      tint: { color: statusColor("attention", light) },
    });
    expect(ink(text("50 GB"))).toMatchObject({ color: light.warning });
    screen.unmount();
    const full = gauge({ tone: "danger" });
    expect(modifierOf(full, "tint")).toMatchObject({
      tint: { color: statusColor("critical", light) },
    });
  });

  it("keeps a default-toned value label muted", () => {
    gauge({ tone: "default" });
    expect(ink(text("50 GB"))).toMatchObject({ color: light.mutedText });
  });
});

describe("ButtonRow (iOS)", () => {
  function button(row: Partial<NativeFormButtonRow> = {}) {
    const sample = { ...sampleRow("button"), ...row };
    show(<ButtonRow row={sample} surface={SURFACE} />);
    return {
      onPress: sample.onPress,
      view: screen.getByTestId(sample.testID ?? "button"),
    };
  }

  it("runs its action in ink", () => {
    const { onPress, view } = button({ symbol: "arrow.clockwise" });
    expect(viewsRenderedBy(ProgressView)).toHaveLength(0);
    expect(prop(view, "role")).toBeUndefined();
    expect(modifierOf(view, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(view, "accessibilityLabel")).toMatchObject({
      label: "Restart",
    });
    expect(modifierOf(view, "listRowBackground")).toBeDefined();
    expect(ink(text("Restart"))).toMatchObject({ color: light.text });
    expect(
      ink(first(nativeViews({ systemName: "arrow.clockwise" }))),
    ).toMatchObject({
      color: light.text,
    });
    fireEvent(view, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("is red and destructive when it removes something", () => {
    const { view } = button({ destructive: true, testID: "delete" });
    expect(view).toHaveProp("role", "destructive");
    expect(ink(text("Restart"))).toMatchObject({ color: light.danger });
  });

  it("is quiet and disabled while disabled", () => {
    const { view } = button({ destructive: true, disabled: true });
    expect(modifierOf(view, "disabled")).toMatchObject({ disabled: true });
    expect(ink(text("Restart"))).toMatchObject({ color: light.subtleText });
  });

  it("spins and takes no second press while busy", () => {
    const { view } = button({ busy: true });
    expect(modifierOf(view, "disabled")).toMatchObject({ disabled: true });
    expect(viewsRenderedBy(ProgressView)).toHaveLength(1);
  });
});

describe("NoteRow (iOS)", () => {
  function note(row: Partial<NativeFormNoteRow> = {}) {
    show(<NoteRow row={{ ...sampleRow("note"), ...row }} surface={SURFACE} />);
    return text("Changes apply on the next start.");
  }

  it("is a muted footnote on the card", () => {
    const shown = note();
    expect(modifierOf(shown, "font")).toMatchObject({ textStyle: "footnote" });
    expect(ink(shown)).toMatchObject({ color: light.mutedText });
    expect(modifierOf(shown, "listRowBackground")).toBeDefined();
  });

  it("leads with a glyph in its tone", () => {
    const shown = note({ symbol: "exclamationmark.triangle", tone: "warning" });
    expect(ink(shown)).toMatchObject({ color: light.warning });
    expect(modifierOf(shown, "listRowBackground")).toBeUndefined();
    expect(
      ink(first(nativeViews({ systemName: "exclamationmark.triangle" }))),
    ).toMatchObject({
      color: light.warning,
    });
    expect(nativeViews({ alignment: "firstTextBaseline" })).toHaveLength(1);
    expect(viewsWithModifier("controlSize")).toHaveLength(0);
  });

  it("leads with a small spinner while loading", () => {
    note({ busy: true, symbol: "clock" });
    expect(nativeViews({ systemName: "clock" })).toHaveLength(0);
    expect(viewsWithModifier("controlSize")).toHaveLength(1);
    expect(nativeViews({ alignment: "center" })).toHaveLength(1);
  });
});

import { Text } from "react-native";
import type {
  NativeFormButtonRow,
  NativeFormHeaderRow,
  NativeFormItemRow,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
import { getTheme } from "../theme";
import {
  accessoryLabel,
  buttonRowColor,
  gaugeColor,
  headerStatusLine,
  itemRowLabel,
  pickerOption,
  renderFormRow,
  renderItemLeading,
  spokenLabel,
  toneColor,
  unitProgress,
  type FormRowRenderers,
  type ItemLeadingViews,
} from "./shared";

const theme = getTheme("light");
const item = (
  overrides: Partial<NativeFormItemRow> = {},
): NativeFormItemRow => ({
  kind: "item",
  id: "i",
  title: "Build",
  ...overrides,
});

describe("toneColor", () => {
  it("colors only status and destructive text, muted by default", () => {
    expect(toneColor(theme, "default")).toBe(theme.text);
    expect(toneColor(theme, "accent")).toBe(theme.primary);
    expect(toneColor(theme, "success")).toBe(theme.success);
    expect(toneColor(theme, "warning")).toBe(theme.warning);
    expect(toneColor(theme, "danger")).toBe(theme.danger);
    expect(toneColor(theme, "muted")).toBe(theme.mutedText);
    expect(toneColor(theme)).toBe(theme.mutedText);
  });
});

describe("spoken labels", () => {
  it("joins the non-empty parts", () => {
    expect(spokenLabel("a", "", null, undefined, false, "b")).toBe("a, b");
  });

  it("reads an item row's leading time with its caption, then title and subtitle", () => {
    expect(
      itemRowLabel(
        item({ leadingText: "9:30", leadingCaption: "AM", subtitle: "Daily" }),
      ),
    ).toBe("9:30 AM, Build, Daily");
    expect(itemRowLabel(item())).toBe("Build");
  });

  it("reads a badge last, unless an accessory takes its place", () => {
    const row = item({ subtitle: "Online", badge: "Too old" });
    expect(itemRowLabel(row)).toBe("Build, Online, Too old");
    const accessory = { title: "Open", onPress: jest.fn() };
    expect(itemRowLabel({ ...row, accessory })).toBe("Build, Online");
  });

  it("names an accessory by its own label or its title", () => {
    const onPress = jest.fn();
    expect(accessoryLabel({ title: "Install", onPress })).toBe("Install");
    expect(
      accessoryLabel({
        title: "Get",
        accessibilityLabel: "Install Notes",
        onPress,
      }),
    ).toBe("Install Notes");
  });
});

describe("renderItemLeading", () => {
  const views: ItemLeadingViews = {
    times: ({ text, caption, color }) => (
      <Text>{`times ${text} ${caption ?? "-"} ${color}`}</Text>
    ),
    tile: (art) => (
      <Text>{`tile ${art.symbol ?? "-"} ${art.image ?? "-"}`}</Text>
    ),
    symbol: (symbol, color) => (
      <Text>{`symbol ${symbol} ${color ?? "-"}`}</Text>
    ),
  };
  const leading = (row: NativeFormItemRow) =>
    renderItemLeading(row, theme, views);
  const text = (value: string) => <Text>{value}</Text>;

  it("leads with times first, in the tone's ink (default ink otherwise)", () => {
    expect(
      leading(item({ leadingText: "9:30", symbol: "clock", tile: true })),
    ).toEqual(text(`times 9:30 - ${theme.text}`));
    expect(
      leading(
        item({
          leadingText: "9:30",
          leadingCaption: "AM",
          leadingTone: "danger",
        }),
      ),
    ).toEqual(text(`times 9:30 AM ${theme.danger}`));
  });

  it("then an image or a tiled symbol", () => {
    expect(leading(item({ image: "file:///icon.png", symbol: "app" }))).toEqual(
      text("tile app file:///icon.png"),
    );
    expect(leading(item({ symbol: "xserve", tile: true }))).toEqual(
      text("tile xserve -"),
    );
  });

  it("then a plain symbol, colored by its status", () => {
    expect(
      leading(item({ symbol: "xmark", symbolStatus: "critical" })),
    ).toEqual(text(`symbol xmark ${statusColor("critical", theme)}`));
    expect(leading(item({ symbol: "folder" }))).toEqual(
      text("symbol folder -"),
    );
    expect(leading(item())).toBeNull();
  });
});

describe("row rules", () => {
  it("renders a row with the renderer of its kind", () => {
    const none = () => null;
    const renderers: FormRowRenderers<[string]> = {
      item: (row, prefix) => <Text>{`${prefix} ${row.title}`}</Text>,
      header: (row, prefix) => <Text>{`${prefix} header ${row.title}`}</Text>,
      text: none,
      toggle: none,
      picker: none,
      stepper: none,
      value: none,
      segmented: none,
      weekdays: none,
      date: none,
      gauge: none,
      button: none,
      link: none,
      profile: none,
      card: none,
      note: none,
    };
    expect(renderFormRow(renderers, "item", item(), "Row")).toEqual(
      <Text>Row Build</Text>,
    );
    const header: NativeFormHeaderRow = {
      kind: "header",
      id: "h",
      title: "api",
      symbol: "xserve",
      actions: [],
      onAction: jest.fn(),
    };
    expect(renderFormRow(renderers, "header", header, "Row")).toEqual(
      <Text>Row header api</Text>,
    );
  });

  it("puts a header's subtitle centered under its title", () => {
    const header: NativeFormHeaderRow = {
      kind: "header",
      id: "h",
      title: "api",
      symbol: "xserve",
      actions: [],
      onAction: jest.fn(),
    };
    expect(headerStatusLine(header)).toBeNull();
    expect(
      headerStatusLine({
        ...header,
        subtitle: "Running",
        subtitleTone: "success",
        status: "positive",
        busy: true,
      }),
    ).toEqual({
      text: "Running",
      tone: "success",
      status: "positive",
      busy: true,
      centered: true,
    });
  });

  it("finds a picker's option in any group", () => {
    const row = {
      kind: "picker" as const,
      id: "p",
      label: "Model",
      value: "b",
      onChange: jest.fn(),
      groups: [
        { options: [{ value: "a", label: "A" }] },
        { title: "More", options: [{ value: "b", label: "B" }] },
      ],
    };
    expect(pickerOption(row, "b")).toEqual({ value: "b", label: "B" });
    expect(pickerOption(row, "z")).toBeUndefined();
  });

  it("limits progress to 0 to 1 and colors a gauge near its limit", () => {
    expect([unitProgress(-1), unitProgress(0.4), unitProgress(3)]).toEqual([
      0, 0.4, 1,
    ]);
    expect(gaugeColor(theme, "danger")).toBe(statusColor("critical", theme));
    expect(gaugeColor(theme, "warning")).toBe(statusColor("attention", theme));
    expect(gaugeColor(theme, undefined)).toBe(theme.primary);
  });

  it("quiets a disabled button row and reddens a destructive one", () => {
    const button: NativeFormButtonRow = {
      kind: "button",
      id: "b",
      title: "Delete",
      onPress: jest.fn(),
    };
    expect(buttonRowColor(theme, button)).toBe(theme.text);
    expect(buttonRowColor(theme, { ...button, destructive: true })).toBe(
      theme.danger,
    );
    expect(
      buttonRowColor(theme, { ...button, destructive: true, disabled: true }),
    ).toBe(theme.subtleText);
  });
});

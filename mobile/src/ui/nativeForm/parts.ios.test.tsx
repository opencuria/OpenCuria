import { fireEvent, render, screen } from "@testing-library/react-native";
import { HStack, Text } from "@expo/ui/swift-ui";
import { padding } from "@expo/ui/swift-ui/modifiers";
import type { NativeFormAccessory } from "../NativeForm.types";
import { actionFill, statusColor } from "../statusColors";
import {
  first,
  modifierOf,
  nativeViews,
  prop,
  spokenAs,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import {
  AccessoryButton,
  LeadingSymbol,
  PROMINENT_STYLE,
  QUICK_ACTION_STYLE,
  RowButton,
  StatusLine,
  SwipeButtons,
  Tile,
  segmentTags,
} from "./parts.ios";

const light = getTheme("light");

function show(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

type HostElement = ReturnType<typeof nativeViews>[number];

/** The style a view's foregroundStyle modifier sets. */
function ink(view: HostElement): unknown {
  return modifierOf(view, "foregroundStyle")?.["style"];
}

describe("parts (iOS)", () => {
  it("floats controls on liquid glass where the system has it", () => {
    expect(QUICK_ACTION_STYLE).toBe("glass");
    expect(PROMINENT_STYLE).toBe("glassProminent");
  });

  it("tags segments with their values and speaks abbreviated ones in full", () => {
    show(
      <HStack>
        {segmentTags([
          { value: "mon", label: "M", accessibilityLabel: "Monday" },
          { value: "all", label: "All" },
        ])}
      </HStack>,
    );
    const monday = first(nativeViews({ text: "M" }));
    expect(modifierOf(monday, "tag")).toMatchObject({ tag: "mon" });
    expect(modifierOf(monday, "accessibilityLabel")).toMatchObject({
      label: "Monday",
    });
    const all = first(nativeViews({ text: "All" }));
    expect(modifierOf(all, "tag")).toMatchObject({ tag: "all" });
    expect(modifierOf(all, "accessibilityLabel")).toBeUndefined();
  });
});

describe("RowButton (iOS)", () => {
  function button(row: Parameters<typeof RowButton>[0]["row"]) {
    show(
      <RowButton row={row} label="Backend, running" modifiers={[padding({})]}>
        <Text>Backend</Text>
      </RowButton>,
    );
    return first(spokenAs("Backend, running"));
  }

  it("is a borderless target found by the row id that runs the row", () => {
    const onPress = jest.fn();
    const target = button({ id: "backend", onPress });
    expect(target).toHaveProp("testID", "backend");
    expect(modifierOf(target, "buttonStyle")).toMatchObject({
      style: "borderless",
    });
    expect(modifierOf(target, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(target, "padding")).toBeDefined();
    fireEvent(target, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("prefers the row's test id", () => {
    const target = button({ id: "backend", testID: "row", onPress: jest.fn() });
    expect(target).toHaveProp("testID", "row");
  });

  it("is disabled without an action or when the row is", () => {
    expect(modifierOf(button({ id: "backend" }), "disabled")).toMatchObject({
      disabled: true,
    });
    screen.unmount();
    const target = button({ id: "b", disabled: true, onPress: jest.fn() });
    expect(modifierOf(target, "disabled")).toMatchObject({ disabled: true });
  });
});

describe("Tile (iOS)", () => {
  it("draws a symbol on a rounded fill", () => {
    show(
      <Tile
        symbol="server.rack"
        size={40}
        radius={10}
        fill="#EEEEEE"
        symbolSize={18}
      />,
    );
    const tile = first(nativeViews({ systemName: "server.rack" }));
    expect(modifierOf(tile, "font")).toMatchObject({
      size: 18,
      weight: "medium",
    });
    expect(ink(tile)).toMatchObject({ color: light.text });
    expect(modifierOf(tile, "frame")).toMatchObject({ width: 40, height: 40 });
    expect(modifierOf(tile, "background")).toMatchObject({
      style: { color: "#EEEEEE" },
      shape: "roundedRectangle",
      cornerRadius: 10,
      roundedCornerStyle: "continuous",
    });
  });

  it("fills the tile with an image instead of the symbol", () => {
    show(
      <Tile
        symbol="server.rack"
        image="file:///icon.png"
        size={72}
        radius={18}
        fill="#EEEEEE"
        symbolSize={30}
      />,
    );
    expect(nativeViews({ systemName: "server.rack" })).toHaveLength(0);
    const image = first(nativeViews({ uiImage: "file:///icon.png" }));
    expect(modifierOf(image, "resizable")).toBeDefined();
    expect(modifierOf(image, "frame")).toMatchObject({ width: 72, height: 72 });
    expect(modifierOf(image, "clipShape")).toMatchObject({ cornerRadius: 18 });
  });

  it("draws nothing without a symbol or image", () => {
    show(
      <HStack testID="tile">
        <Tile size={40} radius={10} fill="#EEEEEE" symbolSize={18} />
      </HStack>,
    );
    expect(viewsWithModifier("frame")).toHaveLength(0);
  });
});

describe("LeadingSymbol (iOS)", () => {
  it("draws ink in a fixed column unless a status colors it", () => {
    show(
      <HStack>
        <LeadingSymbol symbol="bolt" />
        <LeadingSymbol symbol="xmark" color={light.danger} />
      </HStack>,
    );
    const bolt = first(nativeViews({ systemName: "bolt" }));
    expect(ink(bolt)).toMatchObject({ color: light.text });
    expect(modifierOf(bolt, "frame")).toMatchObject({ width: 28 });
    expect(ink(first(nativeViews({ systemName: "xmark" })))).toMatchObject({
      color: light.danger,
    });
  });
});

describe("StatusLine (iOS)", () => {
  it("leads with a status dot hidden from VoiceOver", () => {
    show(<StatusLine text="Running" status="positive" tone="default" />);
    const dot = first(viewsWithModifier("accessibilityHidden"));
    expect(ink(dot)).toMatchObject({
      color: statusColor("positive", light),
    });
    expect(modifierOf(dot, "frame")).toMatchObject({ width: 7, height: 7 });
    const text = first(nativeViews({ text: "Running" }));
    expect(ink(text)).toMatchObject({ color: light.text });
    expect(modifierOf(text, "lineLimit")).toMatchObject({ limit: 1 });
    expect(modifierOf(text, "multilineTextAlignment")).toBeUndefined();
  });

  it("shows a small spinner instead of the dot while busy", () => {
    show(<StatusLine text="Starting" status="positive" busy />);
    expect(viewsWithModifier("accessibilityHidden")).toHaveLength(0);
    expect(first(viewsWithModifier("controlSize"))).toBeTruthy();
    expect(ink(first(nativeViews({ text: "Starting" })))).toMatchObject({
      color: light.mutedText,
    });
  });

  it("centers two lines under a header and leads with nothing without status", () => {
    show(<StatusLine text="Stopped" centered />);
    expect(viewsWithModifier("accessibilityHidden")).toHaveLength(0);
    expect(viewsWithModifier("controlSize")).toHaveLength(0);
    const text = first(nativeViews({ text: "Stopped" }));
    expect(modifierOf(text, "lineLimit")).toMatchObject({ limit: 2 });
    expect(modifierOf(text, "multilineTextAlignment")).toMatchObject({
      alignment: "center",
    });
  });
});

describe("SwipeButtons (iOS)", () => {
  it("tints actions by tone, leaves destructive ones to the system and reports them", () => {
    const onAction = jest.fn();
    show(
      <HStack>
        <SwipeButtons
          actions={[
            { id: "pin", title: "Pin", symbol: "pin" },
            {
              id: "mute",
              title: "Mute",
              symbol: "bell.slash",
              tone: "warning",
            },
            { id: "read", title: "Read", symbol: "envelope", tone: "default" },
            {
              id: "delete",
              title: "Delete",
              symbol: "trash",
              destructive: true,
            },
          ]}
          onAction={onAction}
        />
      </HStack>,
    );
    const tint = (label: string) =>
      modifierOf(first(nativeViews({ label })), "tint")?.["tint"];
    expect(tint("Pin")).toMatchObject({ color: actionFill("accent", light) });
    expect(tint("Read")).toMatchObject({ color: actionFill("accent", light) });
    expect(tint("Mute")).toMatchObject({ color: actionFill("warning", light) });
    const remove = first(nativeViews({ label: "Delete" }));
    expect(remove.props).toMatchObject({
      role: "destructive",
      systemImage: "trash",
    });
    expect(tint("Delete")).toBeUndefined();
    expect(prop(first(nativeViews({ label: "Pin" })), "role")).toBeUndefined();
    fireEvent(remove, "buttonPress");
    expect(onAction).toHaveBeenCalledWith("delete");
  });
});

describe("AccessoryButton (iOS)", () => {
  function accessory(
    props: Partial<NativeFormAccessory> = {},
    inactive?: boolean,
  ) {
    const onPress = jest.fn();
    show(
      <AccessoryButton
        accessory={{ title: "Open", onPress, testID: "open", ...props }}
        {...(inactive === undefined ? {} : { inactive })}
      />,
    );
    return onPress;
  }

  function capsule() {
    const text = first(nativeViews({ text: "Open" }));
    return {
      color: ink(text),
      fill: modifierOf(text, "background")?.["style"],
      disabled: modifierOf(screen.getByTestId("open"), "disabled"),
    };
  }

  it("is a neutral capsule with its own target", () => {
    const onPress = accessory({ accessibilityLabel: "Open Notes" });
    expect(capsule()).toMatchObject({
      color: { color: light.text },
      fill: { color: light.controlFill },
      disabled: { disabled: false },
    });
    const button = screen.getByTestId("open");
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Open Notes",
    });
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("fills a prominent capsule with ink", () => {
    accessory({ prominent: true });
    expect(capsule()).toMatchObject({
      color: { color: light.primaryForeground },
      fill: { color: light.primary },
    });
    expect(
      modifierOf(screen.getByTestId("open"), "accessibilityLabel"),
    ).toMatchObject({ label: "Open" });
  });

  it.each([
    ["disabled", { prominent: true, disabled: true }, undefined],
    ["inside a disabled row", { prominent: true }, true],
  ] as const)("dims a capsule %s", (_, props, inactive) => {
    accessory(props, inactive);
    expect(capsule()).toMatchObject({
      color: { color: light.subtleText },
      fill: { color: light.controlFill },
      disabled: { disabled: true },
    });
  });

  it("spins in place of the capsule while busy", () => {
    accessory({ busy: true });
    expect(nativeViews({ text: "Open" })).toHaveLength(0);
    expect(
      modifierOf(screen.getByTestId("open"), "accessibilityLabel"),
    ).toMatchObject({ label: "Open" });
  });
});

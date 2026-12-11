import { fireEvent, render } from "@testing-library/react-native";
import { Column, ListItem } from "@expo/ui/jetpack-compose";
import type { NativeFormAccessory } from "../NativeForm.types";
import { statusColor } from "../statusColors";
import {
  describedAs,
  first,
  modifierOf,
  modifiersOf,
  nativeViews,
  prop,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import {
  AccessoryButton,
  HeroColumn,
  HeroTitle,
  RowHeadline,
  RowSupportingText,
  Spinner,
  StatusLine,
  Tile,
  controlSemantics,
  listRowModifiers,
  menuItemColors,
  pickerColors,
  rowColors,
  switchColors,
} from "./parts.android";

type Fixtures = typeof import("../testing.fixtures");

// Icons named by their symbol, so a test can tell which one is drawn.
jest.mock("../androidIcons", () =>
  jest.requireActual<Fixtures>("../testing.fixtures").namedAndroidIcons(),
);

const light = getTheme("light");
const dark = getTheme("dark");

function show(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

/** Compose spinners: CircularProgressIndicator's views. */
function spinners() {
  return nativeViews({ trackColor: "#00000000" });
}

describe("parts (Android) colors", () => {
  it("inks list rows on a transparent segment", () => {
    expect(rowColors(dark)).toEqual({
      containerColor: "#00000000",
      contentColor: dark.text,
      leadingContentColor: dark.text,
      trailingContentColor: dark.text,
      supportingContentColor: dark.mutedText,
      overlineContentColor: dark.mutedText,
    });
  });

  it("draws destructive menu entries in the danger color", () => {
    expect(menuItemColors(dark)).toMatchObject({
      textColor: dark.text,
      leadingIconColor: dark.text,
      disabledTextColor: dark.subtleText,
    });
    expect(menuItemColors(dark, true)).toMatchObject({
      textColor: dark.danger,
      trailingIconColor: dark.danger,
      disabledLeadingIconColor: dark.subtleText,
    });
  });

  it("fills a switch's track with ink when on and outlines it when off", () => {
    expect(switchColors(light)).toMatchObject({
      checkedTrackColor: light.primary,
      checkedThumbColor: light.primaryForeground,
      checkedBorderColor: "#00000000",
      uncheckedTrackColor: light.controlFill,
      uncheckedThumbColor: light.subtleText,
      uncheckedBorderColor: light.subtleText,
      disabledCheckedTrackColor: light.subtleText,
      disabledUncheckedBorderColor: light.separator,
    });
  });

  it("keeps date and time dialogs monochrome", () => {
    expect(pickerColors(light)).toMatchObject({
      containerColor: light.raised,
      selectedDayContainerColor: light.primary,
      selectedDayContentColor: light.primaryForeground,
      todayDateBorderColor: light.text,
      disabledDayContentColor: light.subtleText,
      clockDialColor: light.controlFill,
      periodSelectorUnselectedContainerColor: "#00000000",
      timeSelectorUnselectedContainerColor: light.controlFill,
    });
  });
});

describe("parts (Android) modifiers", () => {
  it("names a control for TalkBack and tests, also while it spins", () => {
    expect(controlSemantics("Install", "install")).toEqual([
      { $type: "testID", testID: "install" },
      { $type: "semantics", contentDescription: "Install" },
    ]);
    expect(controlSemantics("Install")).toEqual([
      { $type: "semantics", contentDescription: "Install" },
    ]);
  });

  it("makes a list row full width, findable, spoken and clickable", () => {
    const onClick = jest.fn();
    const modifiers = listRowModifiers(
      { id: "region", testID: "row" },
      "Region, Frankfurt",
      onClick,
    );
    expect(modifiers).toMatchObject([
      { $type: "fillMaxWidth" },
      { $type: "testID", testID: "row" },
      { $type: "semantics", contentDescription: "Region, Frankfurt" },
      { $type: "clickable" },
    ]);
  });

  it("leaves out what a list row does not have", () => {
    expect(listRowModifiers({ id: "region" })).toEqual([
      { $type: "fillMaxWidth" },
      { $type: "testID", testID: "region" },
    ]);
    expect(listRowModifiers({ id: "region" }, "", null)).toEqual([
      { $type: "fillMaxWidth" },
      { $type: "testID", testID: "region" },
      { $type: "semantics", contentDescription: "" },
    ]);
  });
});

describe("Spinner (Android)", () => {
  it("is small and muted unless sized and colored", () => {
    show(
      <Column>
        <Spinner />
        <Spinner edge={14} stroke={3} color={light.danger} />
      </Column>,
    );
    const [plain, custom] = spinners();
    expect(plain?.props).toMatchObject({
      color: light.mutedText,
      strokeWidth: 2,
    });
    expect(plain && modifierOf(plain, "size")).toMatchObject({
      width: 18,
      height: 18,
    });
    expect(custom?.props).toMatchObject({
      color: light.danger,
      strokeWidth: 3,
    });
    expect(custom && modifierOf(custom, "size")).toMatchObject({
      width: 14,
      height: 14,
    });
  });
});

describe("Tile (Android)", () => {
  function tile(art: { symbol?: string; image?: string }) {
    show(<Tile {...art} edge={40} radius={12} fill="#EEEEEE" iconSize={22} />);
  }

  it("draws a bundled symbol in ink on a rounded fill", () => {
    tile({ symbol: "play.fill" });
    const box = first(nativeViews({ contentAlignment: "center" }));
    expect(modifiersOf(box)).toMatchObject([
      { $type: "size", width: 40, height: 40 },
      { $type: "clip", shape: { type: "roundedCorner", radius: 12 } },
      { $type: "background", color: "#EEEEEE" },
    ]);
    const icon = first(nativeViews({ size: 22 }));
    expect(icon).toHaveProp("tint", light.text);
    expect(prop(icon, "source")).toEqual({ uri: "icon:play.fill" });
  });

  it("falls back to the workspace icon for a symbol without a bundled icon", () => {
    tile({ symbol: "hare" });
    expect(prop(first(nativeViews({ size: 22 })), "source")).toEqual({
      uri: "icon:server.rack",
    });
  });

  it("fills the tile with an image, cropped to its corners", () => {
    tile({ symbol: "play.fill", image: "file:///icon.png" });
    expect(nativeViews({ size: 22 })).toHaveLength(0);
    const image = first(nativeViews({ contentScale: "crop" }));
    expect(prop(image, "source")).toMatchObject({ uri: "file:///icon.png" });
    expect(modifiersOf(image)).toMatchObject([
      { $type: "size", width: 40, height: 40 },
      { $type: "clip", shape: { type: "roundedCorner", radius: 12 } },
      { $type: "background", color: "#EEEEEE" },
    ]);
  });
});

describe("StatusLine (Android)", () => {
  it("leads with a status dot and keeps one line", () => {
    show(<StatusLine text="Running" status="positive" tone="success" />);
    const dot = first(
      nativeViews({}).filter(
        (view) => modifierOf(view, "clip")?.["shape"] !== undefined,
      ),
    );
    expect(modifierOf(dot, "background")).toMatchObject({
      color: statusColor("positive", light),
    });
    expect(modifierOf(dot, "size")).toMatchObject({ width: 7, height: 7 });
    expect(first(nativeViews({ text: "Running" })).props).toMatchObject({
      color: light.success,
      maxLines: 1,
      typography: "bodyMedium",
    });
    expect(spinners()).toHaveLength(0);
  });

  it("spins instead of the dot while busy", () => {
    show(<StatusLine text="Starting" status="positive" busy />);
    expect(modifierOf(first(spinners()), "size")).toMatchObject({ width: 14 });
    expect(
      nativeViews({}).filter((view) => modifierOf(view, "clip")),
    ).toHaveLength(0);
    expect(first(nativeViews({ text: "Starting" }))).toHaveProp(
      "color",
      light.mutedText,
    );
  });

  it("centers two lines under a header", () => {
    show(<StatusLine text="Stopped" centered />);
    expect(first(nativeViews({ text: "Stopped" })).props).toMatchObject({
      maxLines: 2,
      textAlign: "center",
    });
  });
});

describe("HeroColumn and HeroTitle (Android)", () => {
  it("centers the hero below the given top and speaks its description", () => {
    show(
      <HeroColumn top={24} description="Ada Lovelace">
        <HeroTitle title="Ada Lovelace" maxLines={1} />
      </HeroColumn>,
    );
    expect(first(describedAs("Ada Lovelace"))).toHaveProp(
      "horizontalAlignment",
      "center",
    );
    expect(
      modifierOf(first(describedAs("Ada Lovelace")), "padding"),
    ).toMatchObject({
      start: 16,
      top: 24,
      end: 16,
      bottom: 8,
    });
    expect(first(nativeViews({ text: "Ada Lovelace" })).props).toMatchObject({
      maxLines: 1,
      typography: "headlineSmall",
      fontWeight: "600",
      textAlign: "center",
      color: light.text,
    });
  });

  it("leaves the speaking to its children without a description", () => {
    show(
      <HeroColumn top={8}>
        <HeroTitle title="Box" maxLines={2} />
      </HeroColumn>,
    );
    expect(
      nativeViews({}).filter((view) => modifierOf(view, "semantics")),
    ).toHaveLength(0);
    expect(first(nativeViews({ text: "Box" }))).toHaveProp("maxLines", 2);
  });
});

describe("RowHeadline and RowSupportingText (Android)", () => {
  it("leads the label with a bundled icon and quiets a disabled row", () => {
    show(
      <ListItem>
        <RowHeadline label="Model" symbol="doc.text" inactive />
        <RowSupportingText text="Offline" tone="danger" />
      </ListItem>,
    );
    expect(nativeViews({ slotName: "leadingContent" })).toHaveLength(1);
    expect(prop(first(nativeViews({ size: 24 })), "source")).toEqual({
      uri: "icon:doc.text",
    });
    expect(first(nativeViews({ text: "Model" }))).toHaveProp(
      "color",
      light.subtleText,
    );
    expect(first(nativeViews({ text: "Offline" }))).toHaveProp(
      "color",
      light.danger,
    );
  });

  it("draws an enabled label in ink with a bundled leading icon", () => {
    show(
      <ListItem>
        <RowHeadline label="Region" symbol="server.rack" />
        <RowSupportingText text="Frankfurt" />
      </ListItem>,
    );
    const icon = first(nativeViews({ size: 24 }));
    expect(icon).toHaveProp("tint", light.text);
    expect(prop(icon, "source")).toEqual({ uri: "icon:server.rack" });
    expect(first(nativeViews({ text: "Region" }))).toHaveProp(
      "color",
      light.text,
    );
    expect(first(nativeViews({ text: "Frankfurt" }))).toHaveProp(
      "color",
      light.mutedText,
    );
  });

  it("draws no leading icon for a symbol without a bundled one", () => {
    show(
      <ListItem>
        <RowHeadline label="Speed" symbol="hare" />
      </ListItem>,
    );
    expect(nativeViews({ size: 24 })).toHaveLength(0);
    expect(first(nativeViews({ text: "Speed" }))).toHaveProp(
      "color",
      light.text,
    );
  });
});

describe("AccessoryButton (Android)", () => {
  function accessory(
    props: Partial<NativeFormAccessory> = {},
    inactive?: boolean,
  ) {
    const onPress = jest.fn();
    show(
      <AccessoryButton
        accessory={{ title: "Install", onPress, testID: "install", ...props }}
        {...(inactive === undefined ? {} : { inactive })}
      />,
    );
    return onPress;
  }

  it("is a neutral pill with its own click target", () => {
    const onPress = accessory({ accessibilityLabel: "Install Notes" });
    const button = first(describedAs("Install Notes"));
    expect(button.props).toMatchObject({
      enabled: true,
      colors: {
        containerColor: light.controlFill,
        contentColor: light.text,
        disabledContainerColor: light.controlFill,
        disabledContentColor: light.subtleText,
      },
    });
    expect(modifierOf(button, "testID")).toMatchObject({ testID: "install" });
    fireEvent(button, "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("fills a prominent pill with ink", () => {
    accessory({ prominent: true });
    expect(prop(first(describedAs("Install")), "colors")).toMatchObject({
      containerColor: light.primary,
      contentColor: light.primaryForeground,
    });
  });

  it.each([
    ["disabled", { disabled: true }, undefined],
    ["inside a disabled row", {}, true],
  ] as const)("disables a pill %s", (_, props, inactive) => {
    accessory(props, inactive);
    expect(first(describedAs("Install"))).toHaveProp("enabled", false);
  });

  it("spins in a 48 dp target that keeps its name while busy", () => {
    accessory({ busy: true });
    const target = first(describedAs("Install"));
    expect(modifierOf(target, "defaultMinSize")).toMatchObject({
      minWidth: 48,
      minHeight: 48,
    });
    expect(modifierOf(target, "testID")).toMatchObject({ testID: "install" });
    expect(modifierOf(first(spinners()), "size")).toMatchObject({ width: 20 });
    expect(nativeViews({ text: "Install" })).toHaveLength(0);
  });
});

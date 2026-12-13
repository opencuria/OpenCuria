import { fireEvent, render, screen } from "@testing-library/react-native";
import type { ModalPrimaryAction as Action } from "./ModalFrame.types";
import { ModalPrimaryAction } from "./ModalPrimaryAction";
import { first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// Icons named by their source, so a test can tell which one is drawn.
jest.mock("./androidIcons", () => ({
  androidIcon: (symbol: string | undefined) =>
    symbol === "folder.badge.plus" ? { uri: `icon:${symbol}` } : null,
  bundledIcon: (name: string) => ({ uri: `bundled:${name}` }),
}));

const light = getTheme("light");

function show(action: Partial<Action> = {}) {
  const onPress = jest.fn();
  render(
    <ThemeProvider initialMode="light">
      <ModalPrimaryAction action={{ title: "Create", onPress, ...action }} />
    </ThemeProvider>,
  );
  return onPress;
}

/** The Material button (a Compose Button or extended FAB). */
function button() {
  return first(
    nativeViews({
      modifiers: expect.arrayContaining([
        expect.objectContaining({ $type: "semantics" }),
      ]),
    }),
  );
}

describe("ModalPrimaryAction (Android)", () => {
  it("confirms with a full-width ink pill", () => {
    const onPress = show({ testID: "create" });
    expect(screen.getByTestId("create")).toHaveStyle({
      paddingHorizontal: 20,
      paddingVertical: 12,
    });
    expect(button().props).toMatchObject({
      enabled: true,
      colors: {
        containerColor: light.primary,
        contentColor: light.primaryForeground,
        disabledContainerColor: light.controlFill,
      },
    });
    expect(prop(button(), "modifiers")).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          $type: "semantics",
          contentDescription: "Create",
        }),
      ]),
    );
    expect(nativeViews({ text: "Create" })).toHaveLength(1);
    expect(nativeViews({ strokeWidth: 2 })).toHaveLength(0);
    fireEvent(button(), "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("disables the pill while disabled", () => {
    show({ disabled: true });
    expect(button()).toHaveProp("enabled", false);
    expect(nativeViews({ strokeWidth: 2 })).toHaveLength(0);
  });

  it("spins inside a disabled pill while busy", () => {
    show({ busy: true });
    expect(button()).toHaveProp("enabled", false);
    expect(first(nativeViews({ strokeWidth: 2 }))).toHaveProp(
      "color",
      light.subtleText,
    );
    expect(nativeViews({ text: "Create" })).toHaveLength(1);
  });

  it("puts an icon action on an extended floating action button", () => {
    const onPress = show({
      title: "New folder",
      symbol: "folder.badge.plus",
      testID: "new-folder",
    });
    expect(button().props).toMatchObject({ containerColor: light.primary });
    expect(prop(button(), "modifiers")).toEqual([
      expect.objectContaining({
        $type: "semantics",
        contentDescription: "New folder",
      }),
      expect.objectContaining({ $type: "testID", testID: "new-folder" }),
    ]);
    expect(first(nativeViews({ size: 24 })).props).toMatchObject({
      source: { uri: "icon:folder.badge.plus" },
      tint: light.primaryForeground,
    });
    expect(first(nativeViews({ pointerEvents: "box-none" }))).toHaveStyle({
      position: "absolute",
      right: 16,
      bottom: 16,
    });
    fireEvent(button(), "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("falls back to the plus icon and dims a disabled floating button that ignores presses", () => {
    const onPress = show({ symbol: "sparkles", disabled: true });
    expect(first(nativeViews({ size: 24 }))).toHaveProp("source", {
      uri: "bundled:plus",
    });
    expect(prop(button(), "modifiers")).toEqual([
      expect.objectContaining({ $type: "semantics" }),
      expect.objectContaining({ $type: "alpha", alpha: 0.38 }),
    ]);
    fireEvent(button(), "buttonPressed");
    expect(onPress).not.toHaveBeenCalled();
  });

  it("ignores presses on a busy floating button without dimming it", () => {
    const onPress = show({ symbol: "folder.badge.plus", busy: true });
    expect(prop(button(), "modifiers")).toEqual([
      expect.objectContaining({ $type: "semantics" }),
    ]);
    fireEvent(button(), "buttonPressed");
    expect(onPress).not.toHaveBeenCalled();
  });
});

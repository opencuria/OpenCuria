import { Animated, Pressable, Text } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { gestureThresholdHaptic } from "../platform/haptics";
import type { NativeContextMenuProps } from "./ContextMenu.types";
import { NativeContextMenu } from "./ContextMenu";
import { first, nativeViews } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the native menu; this one renders Expo UI's views.
jest.unmock("./ContextMenu");
jest.mock("../platform/haptics", () => ({
  gestureThresholdHaptic: jest.fn(),
}));

function menu(props: Partial<NativeContextMenuProps> = {}) {
  const onSelect = jest.fn();
  render(
    <ThemeProvider initialMode="dark">
      <NativeContextMenu
        label="Message"
        actions={[
          { id: "copy", title: "Copy" },
          { id: "edit", title: "Edit", disabled: true },
          { id: "delete", title: "Delete", destructive: true },
        ]}
        onSelect={onSelect}
        {...props}
      >
        {(showMenu) => (
          <Pressable accessibilityRole="button" onLongPress={showMenu}>
            <Text>Bubble</Text>
          </Pressable>
        )}
      </NativeContextMenu>
    </ThemeProvider>,
  );
  return onSelect;
}

function openMenu() {
  fireEvent(screen.getByRole("button"), "longPress");
}

describe("NativeContextMenu (Android)", () => {
  it("shows only its content until a long press opens the menu", () => {
    menu();
    expect(screen.getByText("Bubble")).toBeTruthy();
    expect(nativeViews({ expanded: true })).toHaveLength(0);
    openMenu();
    expect(gestureThresholdHaptic).toHaveBeenCalledTimes(1);
    expect(nativeViews({ expanded: true })).toHaveLength(1);
    expect(nativeViews({ text: "Copy" })).toHaveLength(1);
  });

  it("colors and enables its entries and closes after a choice", () => {
    const onSelect = menu();
    openMenu();
    const dark = getTheme("dark");
    const entries = nativeViews({ onItemPressed: expect.any(Function) });
    expect(entries.map((entry) => entry.props)).toMatchObject([
      { enabled: true, elementColors: { textColor: dark.text } },
      { enabled: false, elementColors: { textColor: dark.text } },
      { enabled: true, elementColors: { textColor: dark.danger } },
    ]);
    fireEvent(first(entries), "itemPressed");
    expect(onSelect).toHaveBeenCalledWith("copy");
    expect(nativeViews({ expanded: true })).toHaveLength(0);
  });

  it("closes without a choice when the menu is dismissed", () => {
    const onSelect = menu();
    openMenu();
    act(() => {
      fireEvent(first(nativeViews({ expanded: true })), "dismissRequest");
    });
    expect(nativeViews({ expanded: true })).toHaveLength(0);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("hides the open menu from touches and assistive technology", () => {
    menu();
    openMenu();
    const overlay = first(
      nativeViews({ importantForAccessibility: "no-hide-descendants" }),
    );
    expect(overlay).toHaveProp("pointerEvents", "none");
    expect(overlay).toHaveProp("accessibilityElementsHidden", true);
  });

  it("lifts its content by six points a side while open, at most 5 %", () => {
    const spring = jest.spyOn(Animated, "spring");
    const target = () => {
      const config = spring.mock.lastCall?.[1];
      return (
        config && { toValue: config.toValue, bounciness: config.bounciness }
      );
    };
    menu();
    const content = first(nativeViews({ collapsable: false }));
    expect(target()).toEqual({ toValue: 1, bounciness: 0 });
    fireEvent(content, "layout", {
      nativeEvent: { layout: { width: 300, height: 40 } },
    });
    openMenu();
    expect(target()).toEqual({ toValue: 1.04, bounciness: 8 });
    act(() => {
      fireEvent(first(nativeViews({ expanded: true })), "dismissRequest");
    });
    expect(target()).toEqual({ toValue: 1, bounciness: 0 });
    fireEvent(content, "layout", {
      nativeEvent: { layout: { width: 100, height: 40 } },
    });
    openMenu();
    expect(target()).toEqual({ toValue: 1.05, bounciness: 8 });
  });
});

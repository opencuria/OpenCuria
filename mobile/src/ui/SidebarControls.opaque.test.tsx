import { render } from "@testing-library/react-native";
import {
  NewChatButton,
  SidebarIconButton,
  SidebarSearchField,
} from "./SidebarControls";
import {
  first,
  modifierOf,
  nativeViews,
  prop,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// Before iOS 26: no liquid glass. The flag is read at import, so this case
// has its own file.
jest.unmock("./SidebarControls");
jest.mock("expo-glass-effect", () => ({ isLiquidGlassAvailable: () => false }));

const light = getTheme("light");

function wrap(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

describe("SidebarControls before iOS 26", () => {
  it("uses bordered buttons instead of glass", () => {
    wrap(
      <SidebarIconButton
        symbol="magnifyingglass"
        label="Search"
        onPress={jest.fn()}
        testID="search"
      />,
    );
    expect(
      modifierOf(first(nativeViews({ testID: "search" })), "buttonStyle"),
    ).toMatchObject({
      style: "bordered",
    });
    wrap(<NewChatButton onPress={jest.fn()} testID="new" />);
    expect(
      modifierOf(first(nativeViews({ testID: "new" })), "buttonStyle"),
    ).toMatchObject({
      style: "borderedProminent",
    });
  });

  it("draws the search capsule on the control fill with a text Cancel", () => {
    wrap(
      <SidebarSearchField
        value=""
        onChange={jest.fn()}
        onCancel={jest.fn()}
        placeholder="Search chats"
        accessibilityLabel="Search"
      />,
    );
    expect(
      modifierOf(first(viewsWithModifier("background")), "background"),
    ).toMatchObject({ style: { color: light.controlFill }, shape: "capsule" });
    expect(viewsWithModifier("glassEffect")).toHaveLength(0);
    const cancel = first(nativeViews({ label: "Cancel" }));
    expect(prop(cancel, "systemImage")).toBeUndefined();
    expect(modifierOf(cancel, "buttonStyle")).toMatchObject({
      style: "borderless",
    });
  });
});

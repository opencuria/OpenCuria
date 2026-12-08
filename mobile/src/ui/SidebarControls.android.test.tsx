import { fireEvent, render, screen } from "@testing-library/react-native";
import {
  AccountButton,
  NewChatButton,
  SidebarIconButton,
  SidebarSearchField,
} from "./SidebarControls";
import { describedAs, first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace these controls; this one renders Expo UI's views.
jest.unmock("./SidebarControls");
const mockIcons = { shipped: true };
jest.mock("./androidIcons", () => ({
  androidIcon: (symbol: string) =>
    mockIcons.shipped ? { uri: `icon:${symbol}` } : null,
  bundledIcon: (name: string) => ({ uri: `bundled:${name}` }),
}));

beforeEach(() => {
  mockIcons.shipped = true;
});

const light = getTheme("light");

function wrap(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

describe("SidebarControls (Android)", () => {
  it("draws the search button as a 48 dp tonal circle with its icon", () => {
    const onPress = jest.fn();
    wrap(
      <SidebarIconButton
        symbol="magnifyingglass"
        label="Search"
        onPress={onPress}
        testID="search"
      />,
    );
    expect(screen.getByTestId("search")).toHaveStyle({ width: 48, height: 48 });
    const button = first(describedAs("Search"));
    expect(prop(button, "colors")).toEqual({
      containerColor: light.surfaceMuted,
      contentColor: light.text,
    });
    expect(first(nativeViews({ size: 24 }))).toHaveProp("source", {
      uri: "icon:magnifyingglass",
    });
    fireEvent(button, "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("draws no icon when the app ships none for the symbol", () => {
    // TS-mobile-1 (8da7c890f): a missing icon renders nothing instead of
    // handing Compose a null source.
    mockIcons.shipped = false;
    wrap(
      <SidebarIconButton
        symbol="magnifyingglass"
        label="Search"
        onPress={jest.fn()}
      />,
    );
    expect(describedAs("Search")).toHaveLength(1);
    expect(nativeViews({ size: 24 })).toHaveLength(0);
  });

  it("shows the initials on a tonal circle that opens Settings", () => {
    const onPress = jest.fn();
    wrap(
      <AccountButton
        initials="AL"
        label="Settings, Ada Lovelace"
        onPress={onPress}
      />,
    );
    expect(nativeViews({ text: "AL" })).toHaveLength(1);
    fireEvent(first(describedAs("Settings, Ada Lovelace")), "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("starts a chat from a filled button in the text color, disabled as asked", () => {
    const onPress = jest.fn();
    wrap(<NewChatButton onPress={onPress} testID="new" />);
    const button = first(describedAs("New chat"));
    expect(button.props).toMatchObject({
      enabled: true,
      colors: { containerColor: light.text, contentColor: light.background },
    });
    expect(first(nativeViews({ size: 20 }))).toHaveProp("source", {
      uri: "bundled:pencil",
    });
    fireEvent(button, "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
    wrap(<NewChatButton onPress={onPress} disabled />);
    expect(first(describedAs("New chat"))).toHaveProp("enabled", false);
  });

  it("searches in the shared pill and closes from a button beside it", () => {
    const onChange = jest.fn();
    const onCancel = jest.fn();
    wrap(
      <SidebarSearchField
        value=""
        onChange={onChange}
        onCancel={onCancel}
        placeholder="Search chats"
        accessibilityLabel="Search chats and workspaces"
        testID="query"
      />,
    );
    const field = first(describedAs("Search chats and workspaces"));
    expect(field).toHaveProp("autoFocus", true);
    expect(nativeViews({ text: "Search chats" })).toHaveLength(1);
    fireEvent(field, "valueChange", { nativeEvent: { text: "tests" } });
    expect(onChange).toHaveBeenCalledWith("tests");
    fireEvent(first(describedAs("Cancel")), "buttonPressed");
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});

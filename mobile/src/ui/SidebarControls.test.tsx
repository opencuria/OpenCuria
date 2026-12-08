import { fireEvent, render } from "@testing-library/react-native";
import {
  AccountButton,
  NewChatButton,
  SidebarIconButton,
  SidebarSearchField,
} from "./SidebarControls";
import type { SidebarSearchFieldProps } from "./SidebarControls.types";
import { first, modifierOf, nativeViews, spokenAs } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// iOS 26 (liquid glass); SidebarControls.opaque.test.tsx covers earlier systems.
// The app's tests replace these controls; this one renders Expo UI's views.
jest.unmock("./SidebarControls");

const dark = getTheme("dark");

function wrap(element: React.ReactElement) {
  render(<ThemeProvider initialMode="dark">{element}</ThemeProvider>);
}

describe("SidebarControls (iOS 26)", () => {
  it("floats the search button as a glass circle in the text color", () => {
    const onPress = jest.fn();
    wrap(
      <SidebarIconButton
        symbol="magnifyingglass"
        label="Search"
        onPress={onPress}
        testID="search"
      />,
    );
    const button = first(nativeViews({ testID: "search" }));
    expect(button.props).toMatchObject({
      label: "Search",
      systemImage: "magnifyingglass",
    });
    expect(modifierOf(button, "buttonStyle")).toMatchObject({ style: "glass" });
    expect(modifierOf(button, "buttonBorderShape")).toMatchObject({
      shape: "circle",
    });
    expect(modifierOf(button, "tint")).toMatchObject({
      tint: { color: dark.text },
    });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Search",
    });
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("shows the initials on a glass circle that opens Settings", () => {
    const onPress = jest.fn();
    wrap(
      <AccountButton
        initials="AL"
        label="Settings, Ada Lovelace"
        onPress={onPress}
        testID="account"
      />,
    );
    const button = first(nativeViews({ testID: "account" }));
    expect(modifierOf(button, "buttonStyle")).toMatchObject({ style: "glass" });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Settings, Ada Lovelace",
    });
    expect(
      modifierOf(first(nativeViews({ text: "AL" })), "foregroundStyle"),
    ).toMatchObject({
      style: { color: dark.text },
    });
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("starts a chat from a prominent capsule, dimmed by the system while disabled", () => {
    const onPress = jest.fn();
    wrap(<NewChatButton onPress={onPress} testID="new" />);
    const button = first(nativeViews({ testID: "new" }));
    expect(modifierOf(button, "buttonStyle")).toMatchObject({
      style: "glassProminent",
    });
    expect(modifierOf(button, "buttonBorderShape")).toMatchObject({
      shape: "capsule",
    });
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "New chat",
    });
    expect(
      modifierOf(first(nativeViews({ text: "New chat" })), "foregroundStyle"),
    ).toMatchObject({
      style: { color: dark.background },
    });
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
    wrap(<NewChatButton onPress={onPress} disabled testID="new" />);
    expect(
      modifierOf(first(nativeViews({ testID: "new" })), "disabled"),
    ).toMatchObject({
      disabled: true,
    });
    expect(
      modifierOf(first(nativeViews({ text: "New chat" })), "foregroundStyle"),
    ).toBeUndefined();
    expect(
      modifierOf(
        first(nativeViews({ systemName: "square.and.pencil" })),
        "foregroundStyle",
      ),
    ).toBeUndefined();
  });

  describe("SidebarSearchField", () => {
    function search(props: Partial<SidebarSearchFieldProps> = {}) {
      const handlers = { onChange: jest.fn(), onCancel: jest.fn() };
      wrap(
        <SidebarSearchField
          value=""
          placeholder="Search chats"
          accessibilityLabel="Search chats and workspaces"
          testID="query"
          {...handlers}
          {...props}
        />,
      );
      return { ...handlers, field: first(nativeViews({ testID: "query" })) };
    }

    it("is a focused glass capsule that reports the query", () => {
      const { field, onChange } = search();
      expect(field.props).toMatchObject({
        autoFocus: true,
        placeholder: "Search chats",
      });
      expect(modifierOf(field, "accessibilityLabel")).toMatchObject({
        label: "Search chats and workspaces",
      });
      expect(modifierOf(field, "submitLabel")).toMatchObject({
        submitLabel: "search",
      });
      expect(modifierOf(field, "autocorrectionDisabled")).toBeDefined();
      expect(nativeViews({ systemName: "magnifyingglass" })).toHaveLength(1);
      expect(spokenAs("Clear search")).toHaveLength(0);
      expect(
        nativeViews({
          modifiers: expect.arrayContaining([
            expect.objectContaining({ $type: "glassEffect" }),
          ]),
        }),
      ).toHaveLength(1);
      fireEvent(field, "textChange", { nativeEvent: { value: "tests" } });
      expect(onChange).toHaveBeenCalledWith("tests");
    });

    it("clears a query and closes from a glass circle", () => {
      const { onChange, onCancel } = search({ value: "tests" });
      fireEvent(first(spokenAs("Clear search")), "buttonPress");
      expect(onChange).toHaveBeenCalledWith("");
      const cancel = first(nativeViews({ label: "Cancel" }));
      expect(cancel).toHaveProp("systemImage", "xmark");
      expect(modifierOf(cancel, "buttonStyle")).toMatchObject({
        style: "glass",
      });
      fireEvent(cancel, "buttonPress");
      expect(onCancel).toHaveBeenCalledTimes(1);
    });
  });
});

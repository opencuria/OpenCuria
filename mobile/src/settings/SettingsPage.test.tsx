import { fireEvent, render } from "@testing-library/react-native";
import type { SettingsNavigation } from "./SettingsContext";
import { SettingsNavigationContext } from "./SettingsContext";
import { SettingsPage } from "./SettingsPage";
import type { SettingsPageProps } from "./SettingsPage.types";
import {
  fireModifierEvent,
  first,
  modifierOf,
  nativeViews,
  toolbarPlacements,
  viewsWithModifier,
} from "../ui/testing.fixtures";
import { ThemeProvider } from "../ui/theme";

// The app's tests replace the page; this one renders Expo UI's SwiftUI views
// (toolbar from ModalToolbar.ios, form from FormContent.ios).
jest.unmock("./SettingsPage");

const navigation: SettingsNavigation = {
  push: jest.fn(),
  pop: jest.fn(),
  replace: jest.fn(),
  popToRoot: jest.fn(),
  close: jest.fn(),
  choose: jest.fn(),
  present: jest.fn(),
};

const SECTIONS: SettingsPageProps["sections"] = [
  {
    id: "general",
    title: "General",
    rows: [{ id: "name", kind: "value", label: "Name", value: "Box" }],
  },
];

function page(props: Partial<SettingsPageProps> = {}) {
  render(
    <ThemeProvider initialMode="dark">
      <SettingsNavigationContext.Provider value={navigation}>
        <SettingsPage title="Plugins" sections={SECTIONS} {...props} />
      </SettingsNavigationContext.Provider>
    </ThemeProvider>,
  );
  return first(viewsWithModifier("navigationTitle"));
}

beforeEach(() => jest.clearAllMocks());

describe("SettingsPage (iOS)", () => {
  it("titles a native form inline in the settings stack", () => {
    const bar = page();
    expect(modifierOf(bar, "navigationTitle")).toMatchObject({
      title: "Plugins",
    });
    expect(modifierOf(bar, "navigationBarTitleDisplayMode")).toMatchObject({
      displayMode: "inline",
    });
    expect(nativeViews({ title: "General" })).toHaveLength(1);
    expect(toolbarPlacements()).toEqual([]);
    expect(modifierOf(bar, "searchable")).toBeUndefined();
  });

  it("closes Settings from the first page", () => {
    page({ root: true });
    expect(toolbarPlacements()).toEqual(["topBarLeading"]);
    fireEvent(first(nativeViews({ label: "Close" })), "buttonPress");
    expect(navigation.close).toHaveBeenCalledTimes(1);
  });

  it("offers the main action and the overflow menu", () => {
    const onPress = jest.fn();
    const onAction = jest.fn();
    page({
      primaryAction: { title: "Add", symbol: "plus", onPress },
      actions: [{ id: "refresh", title: "Refresh" }],
      onAction,
    });
    expect(toolbarPlacements()).toEqual(["primaryAction", "topBarTrailing"]);
    fireEvent(first(nativeViews({ label: "Add" })), "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
    fireEvent(first(nativeViews({ label: "Refresh" })), "buttonPress");
    expect(onAction).toHaveBeenCalledWith("refresh");
  });

  it("hides the main action while the empty state offers the same one", () => {
    const action = { title: "Add plugin", onPress: jest.fn() };
    page({
      sections: [],
      primaryAction: action,
      empty: { title: "No plugins", symbol: "puzzlepiece", action },
    });
    expect(toolbarPlacements()).toEqual([]);
    page({
      sections: [],
      primaryAction: action,
      empty: {
        title: "Failed",
        symbol: "exclamationmark.triangle",
        action: { title: "Retry", onPress: jest.fn() },
      },
    });
    expect(toolbarPlacements()).toEqual(["confirmationAction"]);
  });

  it("searches from the bar", () => {
    const onChange = jest.fn();
    const bar = page({
      search: { value: "", onChange, placeholder: "Search plugins" },
    });
    expect(modifierOf(bar, "searchable")).toMatchObject({
      prompt: "Search plugins",
    });
    fireModifierEvent(bar, "searchable", { text: "git" });
    expect(onChange).toHaveBeenCalledWith("git");
  });
});

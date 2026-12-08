import { fireEvent, render, screen } from "@testing-library/react-native";
import type { SettingsNavigation } from "./SettingsContext";
import { SettingsNavigationContext } from "./SettingsContext";
import { SettingsPage } from "./SettingsPage";
import type { SettingsPageProps } from "./SettingsPage.types";
import { first, nativeViews } from "../ui/testing.fixtures";
import { ThemeProvider, getTheme } from "../ui/theme";

// The app's tests replace the page; this one renders the Android screen with
// the system toolbar (ScreenToolbar.android), the shared NativeForm stand-in
// and the Material main action (ModalPrimaryAction.android).
jest.unmock("./SettingsPage");
const mockForm = jest.fn<undefined, [Record<string, unknown>]>();
jest.mock("../ui/NativeForm", () => ({
  NativeForm: (props: Record<string, unknown>) => {
    mockForm(props);
    return null;
  },
}));

const navigation: SettingsNavigation = {
  push: jest.fn(),
  pop: jest.fn(),
  replace: jest.fn(),
  popToRoot: jest.fn(),
  close: jest.fn(),
  choose: jest.fn(),
  present: jest.fn(),
};

function page(props: Partial<SettingsPageProps> = {}) {
  render(
    <ThemeProvider initialMode="light">
      <SettingsNavigationContext.Provider value={navigation}>
        <SettingsPage
          title="Plugins"
          sections={[]}
          testID="plugins"
          {...props}
        />
      </SettingsNavigationContext.Provider>
    </ThemeProvider>,
  );
  return first(nativeViews({ title: "Plugins" }));
}

beforeEach(() => jest.clearAllMocks());

describe("SettingsPage (Android)", () => {
  it("closes Settings with × from the first page", () => {
    const toolbar = page({ root: true });
    expect(toolbar.props).toMatchObject({
      navigationIcon: "close",
      showClose: true,
    });
    fireEvent(toolbar, "close");
    expect(navigation.close).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("plugins")).toHaveStyle({
      backgroundColor: getTheme("light").background,
    });
  });

  it("goes back with ← from a pushed page", () => {
    const toolbar = page();
    expect(toolbar).toHaveProp("navigationIcon", "back");
    fireEvent(toolbar, "close");
    expect(navigation.pop).toHaveBeenCalledTimes(1);
    expect(navigation.close).not.toHaveBeenCalled();
  });

  it("leaves room above the last row for a floating action button", () => {
    page({
      primaryAction: { title: "Add", symbol: "plus", onPress: jest.fn() },
    });
    expect(mockForm.mock.lastCall?.[0]).toMatchObject({
      contentInsetBottom: 88,
    });
    expect(nativeViews({ containerColor: expect.any(String) })).toHaveLength(1);
  });

  it("needs no room for a confirmation pill or without a main action", () => {
    page({ primaryAction: { title: "Save", onPress: jest.fn() } });
    expect(mockForm.mock.lastCall?.[0]).toMatchObject({
      contentInsetBottom: 0,
    });
    page();
    expect(mockForm.mock.lastCall?.[0]).toMatchObject({
      contentInsetBottom: 0,
    });
  });

  it("hides the main action while the empty state offers the same one", () => {
    const action = {
      title: "Add plugin",
      symbol: "plus" as const,
      onPress: jest.fn(),
    };
    page({
      primaryAction: action,
      empty: { title: "No plugins", symbol: "puzzlepiece", action },
    });
    expect(mockForm.mock.lastCall?.[0]).toMatchObject({
      contentInsetBottom: 0,
    });
    expect(nativeViews({ containerColor: expect.any(String) })).toHaveLength(0);
  });

  it("passes the overflow actions and search to the toolbar", () => {
    const onAction = jest.fn();
    const toolbar = page({
      actions: [{ id: "refresh", title: "Refresh" }],
      onAction,
      search: { value: "", onChange: jest.fn(), placeholder: "Search plugins" },
    });
    fireEvent(toolbar, "menuAction", { nativeEvent: { id: "refresh" } });
    expect(onAction).toHaveBeenCalledWith("refresh");
    expect(nativeViews({ text: "Search plugins" })).toHaveLength(1);
  });
});

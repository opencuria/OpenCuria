import { Pressable, Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { FormNavigationContext } from "../ui/formNavigation";
import { nativeViews, prop } from "../ui/testing.fixtures";
import { SettingsNavigator } from "./SettingsNavigator";

// The app's tests replace the navigator; this one renders the Android stack.
jest.unmock("./SettingsNavigator");

/** A page that pushes a route through the form navigation it is given. */
function Page({ name, next }: { name: string; next: string }) {
  return (
    <FormNavigationContext.Consumer>
      {(navigation) => (
        <Pressable
          accessibilityRole="button"
          onPress={() => navigation?.push(next)}
        >
          <Text>{name}</Text>
        </Pressable>
      )}
    </FormNavigationContext.Consumer>
  );
}

function navigator(path: string[]) {
  const onPathChange = jest.fn();
  render(
    <SettingsNavigator
      path={path}
      onPathChange={onPathChange}
      root={<Page name="Settings" next="models" />}
      renderRoute={(route) => (
        <Page name={`Page ${route}`} next={`${route}/detail`} />
      )}
    />,
  );
  return onPathChange;
}

/** Each page's layer, root first; only the top one takes touches. */
function layers() {
  return nativeViews({ pointerEvents: expect.stringMatching(/^(auto|none)$/) });
}

describe("SettingsNavigator (Android)", () => {
  it("keeps pages mounted beneath the top one, which alone takes touches", () => {
    navigator(["models", "plugins"]);
    expect(screen.getByText("Settings")).toBeTruthy();
    expect(screen.getByText("Page models")).toBeTruthy();
    expect(layers().map((layer) => prop(layer, "pointerEvents"))).toEqual([
      "none",
      "none",
      "auto",
    ]);
  });

  it("lets the root take touches without pushed pages", () => {
    navigator([]);
    expect(layers().map((layer) => prop(layer, "pointerEvents"))).toEqual([
      "auto",
    ]);
  });

  it("pushes a page's route onto the path", () => {
    const onPathChange = navigator(["models"]);
    fireEvent.press(screen.getByText("Page models"));
    expect(onPathChange).toHaveBeenCalledWith(["models", "models/detail"]);
  });
});

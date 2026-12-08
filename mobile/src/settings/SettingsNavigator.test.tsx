import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { field, first, nativeViews, prop } from "../ui/testing.fixtures";
import { ThemeProvider, getTheme } from "../ui/theme";
import { SettingsNavigator } from "./SettingsNavigator";

// The app's tests replace the navigator; this one renders Expo UI's views.
jest.unmock("./SettingsNavigator");

/** The pushed destinations (SwiftUI slots) by their route. */
function destination(route: string) {
  return first(
    nativeViews({ name: "destination" }).filter(
      (slot) => field(prop(slot, "extraProps"), "value") === route,
    ),
  );
}

function navigator(path: string[]) {
  const onPathChange = jest.fn();
  render(
    <ThemeProvider initialMode="dark">
      <SettingsNavigator
        path={path}
        onPathChange={onPathChange}
        root={<Text>Settings</Text>}
        renderRoute={(route) => <Text>{`Page ${route}`}</Text>}
      />
    </ThemeProvider>,
  );
  return onPathChange;
}

describe("SettingsNavigator (iOS)", () => {
  it("stacks a destination per pushed route above the root", () => {
    navigator(["models", "plugin:git"]);
    const stack = first(nativeViews({ path: ["models", "plugin:git"] }));
    expect(stack).toHaveTextContent("Settings", { exact: false });
    expect(destination("models")).toHaveTextContent("Page models");
    expect(destination("plugin:git")).toHaveTextContent("Page plugin:git");
    expect(
      first(nativeViews({ seedColor: getTheme("dark").primary })),
    ).toHaveProp("colorScheme", "dark");
  });

  it("shows only the root without routes", () => {
    navigator([]);
    expect(screen.getByText("Settings")).toBeTruthy();
    expect(nativeViews({ name: "destination" })).toHaveLength(0);
  });

  it("reports the path after a swipe back", () => {
    const onPathChange = navigator(["models", "plugin:git"]);
    fireEvent(
      first(nativeViews({ path: ["models", "plugin:git"] })),
      "pathChange",
      {
        nativeEvent: { path: ["models"] },
      },
    );
    expect(onPathChange).toHaveBeenCalledWith(["models"]);
  });
});

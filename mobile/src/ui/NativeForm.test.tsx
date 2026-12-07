import { render, screen } from "@testing-library/react-native";
import { NativeForm } from "./NativeForm";
import type { NativeFormSection } from "./NativeForm.types";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the native form; this one tests the real one.
jest.unmock("./NativeForm");
jest.mock("@expo/ui/swift-ui", () => {
  const { View } = require("react-native") as typeof import("react-native");
  return {
    Host: (props: Record<string, unknown>) => <View testID="host" {...props} />,
  };
});
const mockContents: Record<string, unknown>[] = [];
jest.mock("./nativeForm/FormContent.ios", () => ({
  NativeFormContent: (props: Record<string, unknown>) => {
    mockContents.push(props);
    return null;
  },
}));

const sections: NativeFormSection[] = [
  { id: "s", rows: [{ kind: "note", id: "n", text: "Hello" }] },
];

describe("NativeForm", () => {
  it("hosts the SwiftUI form in the theme's scheme and colors", () => {
    const onRefresh = jest.fn(() => Promise.resolve());
    render(
      <ThemeProvider initialMode="dark">
        <NativeForm
          sections={sections}
          onRefresh={onRefresh}
          loading
          testID="settings-form"
        />
      </ThemeProvider>,
    );
    const host = screen.getByTestId("settings-form");
    expect(host).toHaveProp("colorScheme", "dark");
    expect(host).toHaveProp("seedColor", getTheme("dark").primary);
    expect(mockContents.at(-1)).toEqual({
      sections,
      onRefresh,
      empty: undefined,
      loading: true,
    });
  });

  it("passes no test id the caller did not give", () => {
    render(
      <ThemeProvider>
        <NativeForm sections={sections} />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("host")).toBeTruthy();
  });
});

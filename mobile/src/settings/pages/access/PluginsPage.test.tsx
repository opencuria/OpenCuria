import { fireEvent, screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { prop } from "../../../ui/testing.fixtures";
import { PluginsPage } from "./PluginsPage";
import { catalog } from "./plugins.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("plugins", () => {
  it("groups plugins by owner and lets members create their own", async () => {
    const { navigation } = renderSettingsPage(<PluginsPage />, {
      admin: false,
      client: mockClient({
        plugins: { list: jest.fn(() => Promise.resolve(catalog)) },
      }),
    });
    expect(await screen.findByText("Your plugins")).toBeTruthy();
    const titles = screen
      .getAllByTestId(/^form-section-/)
      .map((section) => prop(section, "testID"));
    expect(titles).toEqual([
      "form-section-personal",
      "form-section-organization",
      "form-section-builtin",
    ]);
    // Release for the organization is an admin setting.
    expect(
      screen.getByRole("button", {
        name: "Browser, 1 skill · 1 MCP server",
      }),
    ).toBeTruthy();
    expect(screen.queryByText(/Available|Not released/)).toBeNull();
    fireEvent.press(screen.getByTestId("new-plugin"));
    expect(navigation.push).toHaveBeenCalledWith(
      expect.stringMatching(/^plugin-editor:/),
    );
  });
});

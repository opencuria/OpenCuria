import { fireEvent, screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { prop } from "../../../ui/testing.fixtures";
import { PluginsPage } from "./PluginsPage";
import { catalog } from "./plugins.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const mockIcons = jest.fn((...args: unknown[]) => ({
  p3: `file:///cache/opencuria-plugin-icons/a.png#${String(args.length)}`,
}));
jest.mock("./usePluginIcons", () => ({
  usePluginIcons: (plugins: unknown, absolute: unknown) =>
    mockIcons(plugins, absolute),
}));
jest.mock("./pluginIconCache", () => ({ pluginIconCache: () => ({}) }));

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("plugins", () => {
  it("lists integrations, then own plugins, and lets members create theirs", async () => {
    const iconUrl = jest.fn(
      (path: string) => `https://curia.test/api/v1${path}`,
    );
    const { navigation } = renderSettingsPage(<PluginsPage />, {
      admin: false,
      client: mockClient({
        plugins: { list: jest.fn(() => Promise.resolve(catalog)), iconUrl },
      }),
    });
    expect(await screen.findByText("Your plugins")).toBeTruthy();
    const titles = screen
      .getAllByTestId(/^form-section-/)
      .map((section) => prop(section, "testID"));
    expect(titles).toEqual([
      "form-section-catalog",
      "form-section-personal",
      "form-section-organization",
    ]);
    expect(screen.getByText("Integrations")).toBeTruthy();
    expect(
      prop(screen.getByTestId("plugin-p3-image"), "accessibilityHint"),
    ).toBe("file:///cache/opencuria-plugin-icons/a.png#2");
    expect(mockIcons).toHaveBeenLastCalledWith(catalog, iconUrl);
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

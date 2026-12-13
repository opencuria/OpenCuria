import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { confirmAlert, mockClient, renderSettingsPage } from "../../testUtils";
import { PluginPage } from "./PluginPage";
import { catalog, plugin } from "./plugins.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("plugins", () => {
  it("releases a plugin, shows its contents, opens a credential and deletes it", async () => {
    const setActive = jest.fn(() =>
      Promise.resolve(plugin({ org_enabled: true, available: true })),
    );
    const remove = jest.fn(() => Promise.resolve());
    const { navigation, environment } = renderSettingsPage(
      <PluginPage pluginId="p1" />,
      {
        client: mockClient({
          plugins: {
            list: jest.fn(() => Promise.resolve([plugin()])),
            setActive,
            delete: remove,
          },
        }),
      },
    );
    fireEvent.press(
      await screen.findByRole("switch", {
        name: "Available in this organization",
      }),
    );
    await waitFor(() => {
      expect(setActive).toHaveBeenCalledWith("p1", true);
    });
    await waitFor(() => {
      expect(environment.refreshWorkspaces).toHaveBeenCalled();
    });
    await waitFor(() => {
      expect(screen.getByTestId("edit-plugin")).toBeEnabled();
    });
    expect(screen.getByText("Browser automation")).toBeTruthy();
    expect(
      screen.getByRole("link", { name: "Basics, Opens and reads web pages." }),
    ).toBeTruthy();
    expect(
      screen.getByRole("button", {
        name: "Browser, Command · npx -y browser-mcp · 1 secret",
      }),
    ).toBeTruthy();
    fireEvent.press(
      screen.getByRole("button", {
        name: "GitHub, Required · ENV · Each workspace adds its own",
      }),
    );
    expect(navigation.push).toHaveBeenCalledWith("credential-new:svc-env");
    // The plugin brings this credential itself: nothing to add.
    expect(screen.getByText("API_TOKEN (Browser)")).toBeTruthy();
    expect(screen.getByText("Uses “Browser: API_TOKEN”")).toBeTruthy();
    fireEvent.press(screen.getByTestId("edit-plugin"));
    expect(navigation.push).toHaveBeenCalledWith(
      expect.stringMatching(/^plugin-editor:/),
    );
    const alert = confirmAlert("Delete");
    fireEvent.press(screen.getByRole("button", { name: "Delete plugin" }));
    await alert.press();
    expect(remove).toHaveBeenCalledWith("p1");
  });

  it("shows members a built-in plugin without release or editing", async () => {
    renderSettingsPage(<PluginPage pluginId="p3" />, {
      admin: false,
      client: mockClient({
        plugins: { list: jest.fn(() => Promise.resolve(catalog)) },
      }),
    });
    expect(await screen.findByText("Skills")).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByTestId("edit-plugin")).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete plugin" })).toBeNull();
  });
});

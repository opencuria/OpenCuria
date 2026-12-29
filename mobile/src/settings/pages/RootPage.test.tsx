import { fireEvent, screen } from "@testing-library/react-native";
import { ApiRequestError } from "@opencuria/client/api";
import { actAsync } from "../../ui/testing.fixtures";
import type { Organization } from "@opencuria/client/types/account";
import {
  confirmAlert,
  mockClient,
  renderSettingsPage,
  testOrganization,
  testUser,
} from "../testUtils";
import { RootPage } from "./RootPage";

jest.mock("expo-application", () => ({ nativeBuildVersion: "42" }));
jest.mock("expo-constants", () => ({
  __esModule: true,
  default: { expoConfig: { extra: { opencuriaVersion: "1.4" } } },
}));
const mockNotifications = { notifications: true };
jest.mock("../../notifications/NotificationContext", () => ({
  useNotifications: () => ({ state: mockNotifications, controller: null }),
}));

const other: Organization = { ...testOrganization, id: "org-2", name: "Lab" };

function rootPage(options: { admin?: boolean; offline?: boolean } = {}) {
  return renderSettingsPage(<RootPage />, {
    client: mockClient({}),
    admin: options.admin ?? true,
    environment: {
      offline: options.offline ?? false,
      organizations: [testOrganization, other],
      serverUrl: "https://curia.example:8443/api",
    },
  });
}
const links = () =>
  screen.getAllByRole("link").map((link): unknown => link.props["testID"]);

describe("RootPage", () => {
  it("shows the account, its organization and every page to admins", () => {
    rootPage();
    expect(screen.getByLabelText("Ada Lovelace")).toBeTruthy();
    expect(screen.getByText("AL")).toBeTruthy();
    expect(
      screen.getByText("You manage this organization's settings."),
    ).toBeTruthy();
    expect(screen.getByText("Role: Admin")).toBeTruthy();
    expect(screen.getByText("Server: curia.example:8443")).toBeTruthy();
    expect(screen.getByText("Email: ada@example.com")).toBeTruthy();
    expect(links()).toEqual([
      "settings-providers",
      "settings-agents",
      "settings-plugins",
      "settings-credentials",
      "settings-policy",
      "settings-captured-images",
      "settings-image-definitions",
      "settings-runners",
      "settings-api-keys",
      "settings-credential-services",
      "settings-notifications",
      "settings-profile",
      "settings-password",
      "settings-devices",
    ]);
    expect(
      screen.getByRole("link", { name: "Notifications, On" }),
    ).toBeTruthy();
    expect(screen.getByText("OpenCuria 1.4 (42)")).toBeTruthy();
  });

  it("shows members only the pages they may use", () => {
    rootPage({ admin: false });
    expect(screen.getByText("Role: Member")).toBeTruthy();
    expect(
      screen.getByText("You are a member of this organization."),
    ).toBeTruthy();
    expect(links()).toEqual([
      "settings-providers",
      "settings-plugins",
      "settings-credentials",
      "settings-captured-images",
      "settings-api-keys",
      "settings-notifications",
      "settings-profile",
      "settings-password",
      "settings-devices",
    ]);
  });

  describe("the installation's version", () => {
    const instancePage = async (
      version: () => Promise<{ version: string; major: number }>,
      own = {},
    ) => {
      renderSettingsPage(<RootPage />, {
        client: mockClient({ instance: { version } }),
        admin: false,
        environment: { isInstanceAdmin: true, ...own },
      });
      await actAsync(() => undefined);
      return links().includes("settings-instance");
    };
    const answers = jest.fn(() =>
      Promise.resolve({ version: "1.4", major: 1 }),
    );

    it("is for instance admins, whatever they are in the organization", async () => {
      await expect(instancePage(answers)).resolves.toBe(true);
      answers.mockClear();
      await expect(
        instancePage(answers, { isInstanceAdmin: false }),
      ).resolves.toBe(false);
      expect(answers).not.toHaveBeenCalled();
    });

    it("is missing on a server that cannot tell it", async () => {
      // LEGACY(server-without-version)
      await expect(
        instancePage(() =>
          Promise.reject(new ApiRequestError(404, "Not Found")),
        ),
      ).resolves.toBe(false);
    });
  });

  it("offers no password change to accounts without a password", () => {
    renderSettingsPage(<RootPage />, {
      client: mockClient({}),
      environment: { user: { ...testUser, has_password: false } },
    });
    expect(screen.getByRole("link", { name: "Profile" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Password" })).toBeNull();
    expect(
      screen.getByRole("link", { name: "Signed-in devices" }),
    ).toBeTruthy();
  });

  it("switches to another organization or creates one", () => {
    const { environment, navigation } = rootPage();
    fireEvent.press(screen.getByRole("button", { name: "Switch" }));
    fireEvent.press(screen.getByRole("button", { name: "Acme" }));
    expect(environment.selectOrganization).not.toHaveBeenCalled();
    fireEvent.press(screen.getByRole("button", { name: "Switch" }));
    fireEvent.press(screen.getByRole("button", { name: "Lab" }));
    expect(environment.selectOrganization).toHaveBeenCalledWith("org-2");
    fireEvent.press(screen.getByRole("button", { name: "Switch" }));
    fireEvent.press(screen.getByRole("button", { name: "New organization" }));
    expect(navigation.push).toHaveBeenCalledWith("new-organization");
  });

  it("offers only what works offline", () => {
    rootPage({ offline: true });
    expect(
      screen.getByText(
        "You’re offline. The other settings return once OpenCuria reconnects.",
      ),
    ).toBeTruthy();
    expect(screen.queryAllByRole("link")).toEqual([]);
    expect(screen.queryByRole("button", { name: "Switch" })).toBeNull();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
  });

  it("changes the appearance", () => {
    rootPage();
    fireEvent.press(screen.getByRole("button", { name: "Dark" }));
    expect(screen.getByRole("button", { name: "Dark" })).toBeSelected();
  });

  it("signs out after confirming", async () => {
    const { environment } = rootPage();
    const alert = confirmAlert("Sign out");
    fireEvent.press(screen.getByRole("button", { name: "Sign out" }));
    expect(environment.signOut).not.toHaveBeenCalled();
    await alert.press();
    expect(environment.signOut).toHaveBeenCalled();
  });
});

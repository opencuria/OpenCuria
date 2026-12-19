import { Linking } from "react-native";
import {
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react-native";
import {
  confirmAlert,
  mockClient,
  renderSettingsPage,
  testCredential,
} from "../../testUtils";
import { prop } from "../../../ui/testing.fixtures";
import { CredentialPage } from "./CredentialPage";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("credentials", () => {
  it("sends only changed fields and deletes after confirmation", async () => {
    const update = jest.fn(() => Promise.resolve(testCredential({})));
    const remove = jest.fn(() => Promise.resolve());
    const { navigation } = renderSettingsPage(
      <CredentialPage credentialId="cred-1" />,
      {
        admin: false,
        client: mockClient({
          credentials: {
            list: jest.fn(() => Promise.resolve([testCredential({})])),
            update,
            delete: remove,
          },
        }),
      },
    );
    expect(
      await screen.findByText("Environment variable: GITHUB_TOKEN"),
    ).toBeTruthy();
    expect(screen.getByTestId("save-credential")).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("New value"), "ghp_new");
    fireEvent.press(screen.getByTestId("save-credential"));
    await waitFor(() => {
      expect(update).toHaveBeenCalledWith("cred-1", { value: "ghp_new" });
    });
    // Destructive actions stand alone in the last section.
    const sections = screen.getAllByTestId(/^form-section-/);
    expect(sections.map((section) => prop(section, "testID")).at(-1)).toBe(
      "form-section-danger",
    );
    const alert = confirmAlert("Delete");
    fireEvent.press(
      within(screen.getByTestId("form-section-danger")).getByRole("button", {
        name: "Delete credential",
      }),
    );
    await alert.press();
    expect(remove).toHaveBeenCalledWith("cred-1");
    expect(navigation.pop).toHaveBeenCalled();
  });

  const websiteLogin = testCredential({
    id: "cred-login",
    name: "GitHub login",
    credential_type: "website_login",
    service_name: "Website Login",
    env_var_name: "",
    username: "alice",
    allowed_origins: ["https://github.com"],
  });

  it("shows a website login with its usage and saves a changed login", async () => {
    const update = jest.fn(() => Promise.resolve(websiteLogin));
    const usage = jest.fn(() =>
      Promise.resolve([
        {
          id: "u1",
          created_at: "2026-10-01T00:00:00Z",
          user_label: "Alice",
          workspace_name: "demo",
          origin: "https://github.com",
          result: "submitted" as const,
        },
      ]),
    );
    renderSettingsPage(<CredentialPage credentialId="cred-login" />, {
      admin: false,
      client: mockClient({
        credentials: {
          list: jest.fn(() => Promise.resolve([websiteLogin])),
          update,
          usage,
        },
      }),
    });
    expect(
      await screen.findByText("Type: Website login · Personal"),
    ).toBeTruthy();
    expect(
      screen.getByText("Allowed origins: https://github.com"),
    ).toBeTruthy();
    const log = within(await screen.findByTestId("form-section-usage"));
    expect(log.getByText("https://github.com")).toBeTruthy();
    expect(
      log.getByText(/^Filled in and submitted · Alice · demo/),
    ).toBeTruthy();
    expect(usage).toHaveBeenCalledWith("cred-login");

    expect(screen.getByLabelText("User name")).toHaveProp("value", "alice");
    expect(screen.getByLabelText("New password")).toHaveProp("value", "");
    expect(screen.getByTestId("save-credential")).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("New password"), "n3w");
    fireEvent.press(screen.getByRole("switch", { name: "Remove TOTP" }));
    fireEvent.press(screen.getByTestId("save-credential"));
    await waitFor(() => {
      expect(update).toHaveBeenCalledWith("cred-login", {
        website_login: {
          username: "alice",
          allowed_origins: ["https://github.com"],
          password: "n3w",
          totp_seed: "",
        },
      });
    });
    // The typed password is gone after saving.
    await waitFor(() => {
      expect(screen.getByLabelText("New password")).toHaveProp("value", "");
    });
  });

  it("offers Retry when the usage of a website login cannot load", async () => {
    const usage = jest
      .fn()
      .mockRejectedValueOnce(new Error("Usage unavailable"))
      .mockResolvedValueOnce([]);
    renderSettingsPage(<CredentialPage credentialId="cred-login" />, {
      client: mockClient({
        credentials: {
          list: jest.fn(() => Promise.resolve([websiteLogin])),
          usage,
        },
      }),
    });
    expect(await screen.findByText("Usage unavailable")).toBeTruthy();
    fireEvent.press(
      within(screen.getByTestId("form-section-usage")).getByRole("button", {
        name: "Retry",
      }),
    );
    expect(await screen.findByText("Not used yet.")).toBeTruthy();
    expect(usage).toHaveBeenCalledTimes(2);
  });

  it("offers Retry when the credential cannot load", async () => {
    const list = jest
      .fn()
      .mockRejectedValueOnce(new Error("Server unavailable"))
      .mockResolvedValueOnce([testCredential({})]);
    renderSettingsPage(<CredentialPage credentialId="cred-1" />, {
      client: mockClient({ credentials: { list } }),
    });
    expect(await screen.findByText("Server unavailable")).toBeTruthy();
    expect(screen.getByText("Couldn’t load credential")).toBeTruthy();
    expect(screen.queryByText("Credential unavailable")).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Service: GitHub")).toBeTruthy();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("keeps organization credentials read-only for members", async () => {
    renderSettingsPage(<CredentialPage credentialId="cred-1" />, {
      admin: false,
      client: mockClient({
        credentials: {
          list: jest.fn(() =>
            Promise.resolve([
              testCredential({ scope: "organization", created_by_id: 99 }),
            ]),
          ),
        },
      }),
    });
    expect(await screen.findByText("Service: GitHub")).toBeTruthy();
    expect(screen.queryByTestId("save-credential")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Delete credential" }),
    ).toBeNull();
  });

  it("reconnects OAuth in the browser and disconnects after confirmation", async () => {
    const openURL = jest.spyOn(Linking, "openURL").mockResolvedValue(true);
    const disconnectOAuth = jest.fn(() => Promise.resolve());
    renderSettingsPage(<CredentialPage credentialId="cred-2" />, {
      client: mockClient({
        credentials: {
          list: jest.fn(() =>
            Promise.resolve([
              testCredential({
                id: "cred-2",
                credential_type: "mcp_oauth",
                env_var_name: "",
                oauth_reconnect_required: true,
              }),
            ]),
          ),
          disconnectOAuth,
        },
      }),
    });
    fireEvent.press(
      await screen.findByRole("button", { name: "Reconnect in browser" }),
    );
    expect(openURL).toHaveBeenCalledWith(
      "https://curia.example/?settings=credentials&reconnect_credential=cred-2",
    );
    const alert = confirmAlert("Disconnect");
    fireEvent.press(screen.getByRole("button", { name: "Disconnect" }));
    await alert.press();
    expect(disconnectOAuth).toHaveBeenCalledWith("cred-2");
    openURL.mockRestore();
  });
});

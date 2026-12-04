import { Linking } from "react-native";
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react-native";
import {
  confirmAlert,
  mockClient,
  pushedChoice,
  renderSettingsPage,
  testCredential,
  testService,
} from "../../testUtils";
import { prop } from "../../../ui/testing.fixtures";
import { CredentialPage } from "./CredentialPage";
import { CredentialsPage } from "./CredentialsPage";
import { NewCredentialPage } from "./NewCredentialPage";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("credentials", () => {
  it("lists credentials with their OAuth state", async () => {
    const { navigation } = renderSettingsPage(<CredentialsPage />, {
      client: mockClient({
        credentials: {
          list: jest.fn(() =>
            Promise.resolve([
              testCredential({}),
              testCredential({
                id: "cred-2",
                name: "Notion",
                credential_type: "mcp_oauth",
                service_name: "Notion",
                oauth_reconnect_required: true,
              }),
            ]),
          ),
        },
      }),
    });
    fireEvent.press(
      await screen.findByRole("button", {
        name: "Notion, Notion · Personal · OAuth · Reconnect required",
      }),
    );
    expect(navigation.push).toHaveBeenCalledWith("credential:cred-2");
  });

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

  it("creates a shared environment credential for an active service", async () => {
    const create = jest.fn(() => Promise.resolve(testCredential({})));
    const { navigation } = renderSettingsPage(<NewCredentialPage />, {
      client: mockClient({
        credentials: {
          list: jest.fn(() => Promise.resolve([])),
          listServices: jest.fn(() =>
            Promise.resolve([
              testService({}),
              testService({ id: "svc-off", name: "Old", is_active: false }),
            ]),
          ),
          create,
        },
      }),
    });
    fireEvent.press(await screen.findByTestId("credential-service"));
    const choice = pushedChoice(navigation);
    expect(choice.groups[0]?.options.map((option) => option.label)).toEqual([
      "GitHub",
    ]);
    act(() => {
      choice.onSelect("svc-env");
    });
    expect(screen.getByTestId("save-new-credential")).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Value"), "ghp_secret");
    fireEvent.press(
      screen.getByRole("switch", { name: "Share with entire organization" }),
    );
    fireEvent.press(screen.getByTestId("save-new-credential"));
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith({
        service_id: "svc-env",
        name: undefined,
        value: "ghp_secret",
        organization_credential: true,
      });
    });
  });
});

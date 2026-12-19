import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import {
  mockClient,
  pushedChoice,
  renderSettingsPage,
  testCredential,
  testService,
} from "../../testUtils";
import { NewCredentialPage } from "./NewCredentialPage";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("credentials", () => {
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

  it("creates a website login once it has a password and an origin", async () => {
    const create = jest.fn(() => Promise.resolve(testCredential({})));
    const { navigation } = renderSettingsPage(<NewCredentialPage />, {
      admin: false,
      client: mockClient({
        credentials: {
          list: jest.fn(() => Promise.resolve([])),
          listServices: jest.fn(() =>
            Promise.resolve([
              testService({
                id: "svc-login",
                name: "Website Login",
                credential_type: "website_login",
                env_var_name: "",
              }),
            ]),
          ),
          create,
        },
      }),
    });
    fireEvent.press(await screen.findByTestId("credential-service"));
    const choice = pushedChoice(navigation);
    expect(choice.groups[0]?.options).toEqual([
      expect.objectContaining({
        label: "Website Login",
        subtitle: "Website login",
      }),
    ]);
    act(() => {
      choice.onSelect("svc-login");
    });
    fireEvent.changeText(screen.getByLabelText("User name"), "alice");
    fireEvent.changeText(screen.getByLabelText("Password"), "s3cret");
    expect(screen.getByTestId("save-new-credential")).toBeDisabled();
    fireEvent.changeText(
      screen.getByLabelText("Allowed origins"),
      "https://github.com\nhttps://github.com",
    );
    expect(screen.queryByLabelText("Value")).toBeNull();
    expect(screen.getByText(/without seeing the password/)).toBeTruthy();
    fireEvent.press(screen.getByTestId("save-new-credential"));
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith({
        service_id: "svc-login",
        website_login: {
          username: "alice",
          password: "s3cret",
          totp_seed: null,
          allowed_origins: ["https://github.com"],
        },
        organization_credential: false,
      });
    });
    expect(navigation.pop).toHaveBeenCalled();
  });
});

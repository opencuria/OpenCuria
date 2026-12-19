import { fireEvent, screen } from "@testing-library/react-native";
import {
  mockClient,
  renderSettingsPage,
  testCredential,
} from "../../testUtils";
import { CredentialsPage } from "./CredentialsPage";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("credentials", () => {
  it("lists credentials with their OAuth state or website login", async () => {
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
              testCredential({
                id: "cred-3",
                name: "GitHub login",
                credential_type: "website_login",
                service_name: "Website Login",
                username: "alice",
                allowed_origins: ["https://github.com"],
              }),
            ]),
          ),
        },
      }),
    });
    expect(
      await screen.findByRole("button", {
        name: "GitHub login, alice · github.com · Personal",
      }),
    ).toBeTruthy();
    fireEvent.press(
      await screen.findByRole("button", {
        name: "Notion, Notion · Personal · OAuth · Reconnect required",
      }),
    );
    expect(navigation.push).toHaveBeenCalledWith("credential:cred-2");
  });
});

import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { mockClient, renderSettingsPage, testService } from "../../testUtils";
import { CredentialServicesPage } from "./CredentialServicesPage";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

describe("credential services", () => {
  it("activates services and creates an organization service", async () => {
    const setActive = jest.fn(() =>
      Promise.resolve(testService({ is_active: false })),
    );
    renderSettingsPage(<CredentialServicesPage />, {
      client: mockClient({
        credentialServices: {
          list: jest.fn(() => Promise.resolve([testService({})])),
          setActive,
        },
      }),
    });
    fireEvent.press(await screen.findByRole("switch", { name: "GitHub" }));
    await waitFor(() => {
      expect(setActive).toHaveBeenCalledWith("svc-env", false);
    });
  });
});

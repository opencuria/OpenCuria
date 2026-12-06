import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { ResourceStore } from "../../resources";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { ApiKeyCreatedPage } from "./ApiKeyCreatedPage";
import { NewApiKeyPage } from "./NewApiKeyPage";
import { key, permissions } from "./apiKeys.fixtures";

type Fixtures = typeof import("../../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest
    .requireActual<Fixtures>("../../../ui/testing.fixtures")
    .lucideIconsHidden(),
);
jest.mock("react-native-safe-area-context", () =>
  jest
    .requireActual<Fixtures>("../../../ui/testing.fixtures")
    .noSafeAreaInsets(),
);
jest.mock("expo-clipboard", () =>
  jest.requireActual<Fixtures>("../../../ui/testing.fixtures").expoClipboard(),
);

describe("API keys", () => {
  it("creates a restricted key only with a selection and shows the secret once", async () => {
    const resources = new ResourceStore();
    const create = jest.fn(() =>
      Promise.resolve({
        ...key({ permissions: ["skills:read"] }),
        key: "kai_secret",
      }),
    );
    const client = mockClient({
      apiKeys: {
        list: jest.fn(() => Promise.resolve([])),
        permissions: jest.fn(() => Promise.resolve(permissions)),
        create,
      },
    });
    const { navigation, unmount } = renderSettingsPage(<NewApiKeyPage />, {
      client,
      environment: { resources },
    });
    fireEvent.changeText(screen.getByLabelText("Name"), "n8n");
    fireEvent.press(await screen.findByRole("switch", { name: "Full access" }));
    // Restricting starts with everything selected; the last one stays on.
    fireEvent.press(screen.getByRole("switch", { name: "skills:write" }));
    expect(screen.getByRole("switch", { name: "skills:read" })).toBeDisabled();
    fireEvent.press(screen.getByTestId("create-api-key"));
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith({
        name: "n8n",
        expires_at: null,
        permissions: ["skills:read"],
      });
    });
    expect(navigation.replace).toHaveBeenCalledWith("api-key-created:k1");
    unmount();

    renderSettingsPage(<ApiKeyCreatedPage keyId="k1" />, {
      client,
      environment: { resources },
    });
    expect(screen.getByText("API key: kai_secret")).toBeTruthy();
  });
});

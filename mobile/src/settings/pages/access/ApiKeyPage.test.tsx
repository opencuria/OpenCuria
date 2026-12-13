import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { confirmAlert, mockClient, renderSettingsPage } from "../../testUtils";
import { ApiKeyPage } from "./ApiKeyPage";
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

describe("API keys", () => {
  it("treats a key with every permission as full access and revokes it", async () => {
    const revoke = jest.fn(() => Promise.resolve());
    const updatePermissions = jest.fn(() =>
      Promise.resolve(key({ permissions: ["skills:read"] })),
    );
    renderSettingsPage(<ApiKeyPage keyId="k1" />, {
      client: mockClient({
        apiKeys: {
          list: jest.fn(() => Promise.resolve([key()])),
          permissions: jest.fn(() => Promise.resolve(permissions)),
          revoke,
          updatePermissions,
        },
      }),
    });
    const full = await screen.findByRole("switch", { name: "Full access" });
    expect(full).toBeChecked();
    fireEvent.press(full);
    fireEvent.press(screen.getByRole("switch", { name: "skills:write" }));
    await waitFor(() => {
      expect(updatePermissions).toHaveBeenCalledWith("k1", ["skills:read"]);
    });
    const alert = confirmAlert("Revoke");
    fireEvent.press(screen.getByRole("button", { name: "Revoke key" }));
    await alert.press();
    expect(revoke).toHaveBeenCalledWith("k1");
    expect(
      await screen.findByText("Revoked keys cannot be used or changed."),
    ).toBeTruthy();
  });
});

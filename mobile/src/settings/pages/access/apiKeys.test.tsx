import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import type {
  ApiKey,
  ApiKeyPermission,
} from "@opencuria/client/types/credentials";
import { ResourceStore } from "../../resources";
import { confirmAlert, mockClient, renderSettingsPage } from "../../testUtils";
import { actAsync } from "../../../ui/testing.fixtures";
import { ApiKeyCreatedPage } from "./ApiKeyCreatedPage";
import { ApiKeyPage } from "./ApiKeyPage";
import { ApiKeysPage } from "./ApiKeysPage";
import { NewApiKeyPage } from "./NewApiKeyPage";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));
jest.mock("expo-clipboard", () => ({
  setStringAsync: jest.fn(() => Promise.resolve(true)),
}));

describe("API keys", () => {
  const permissions: ApiKeyPermission[] = [
    {
      value: "skills:read",
      label: "",
      description: "Read skills",
      group: "skills",
    },
    {
      value: "skills:write",
      label: "",
      description: "Write skills",
      group: "skills",
    },
  ];
  const key = (overrides: Partial<ApiKey> = {}): ApiKey => ({
    id: "k1",
    name: "n8n",
    key_prefix: "kai_ab12",
    is_active: true,
    created_at: "2026-10-01T00:00:00Z",
    last_used_at: null,
    expires_at: null,
    permissions: ["skills:read", "skills:write"],
    ...overrides,
  });

  it("keeps the keys and offers Retry when a refresh fails", async () => {
    const list = jest
      .fn()
      .mockResolvedValueOnce([key()])
      .mockRejectedValueOnce(new Error("Server unavailable"))
      .mockResolvedValueOnce([key()]);
    const client = mockClient({
      apiKeys: {
        list,
        permissions: jest.fn(() => Promise.resolve(permissions)),
      },
    });
    const { environment } = renderSettingsPage(<ApiKeysPage />, { client });
    expect(await screen.findByTestId("key-k1")).toBeTruthy();
    await act(() =>
      environment.resources.load("api-keys", () => client.apiKeys.list(), true),
    );
    expect(screen.getByText("Server unavailable")).toBeTruthy();
    expect(screen.getByTestId("key-k1")).toBeTruthy();
    expect(screen.queryByText("Couldn’t load API keys")).toBeNull();
    await actAsync(() => {
      fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    });
    expect(list).toHaveBeenCalledTimes(3);
    expect(screen.queryByText("Server unavailable")).toBeNull();
  });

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

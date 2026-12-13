import { act, fireEvent, screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { actAsync } from "../../../ui/testing.fixtures";
import { ApiKeysPage } from "./ApiKeysPage";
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
    const listAgain = () => client.apiKeys.list();
    await act(() => environment.resources.load("api-keys", listAgain, true));
    expect(screen.getByText("Server unavailable")).toBeTruthy();
    expect(screen.getByTestId("key-k1")).toBeTruthy();
    expect(screen.queryByText("Couldn’t load API keys")).toBeNull();
    await actAsync(() => {
      fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    });
    expect(list).toHaveBeenCalledTimes(3);
    expect(screen.queryByText("Server unavailable")).toBeNull();
  });
});

import { act, fireEvent, screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { ApiKeyCreatedPage } from "./ApiKeyCreatedPage";
import { key, permissions } from "./apiKeys.fixtures";
import { apiKeySecret } from "./NewApiKeyPage";

const client = mockClient({
  apiKeys: {
    list: jest.fn(() => Promise.resolve([key()])),
    permissions: jest.fn(() => Promise.resolve(permissions)),
  },
});

describe("ApiKeyCreatedPage", () => {
  it("shows the new key's secret once and forgets it when done", async () => {
    const view = renderSettingsPage(<ApiKeyCreatedPage keyId="k1" />, {
      client,
    });
    act(() => {
      view.environment.resources.set(apiKeySecret("k1"), "kai_ab12secret");
    });
    expect(await screen.findByText("API key: kai_ab12secret")).toBeTruthy();
    expect(await screen.findByText("n8n")).toBeTruthy();
    expect(
      screen.getByText(
        /Use Authorization: Bearer kai_ab12… or X-API-Key: kai_ab12…\.$/,
      ),
    ).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Done" }));
    expect(view.navigation.pop).toHaveBeenCalled();
    expect(
      view.environment.resources.get<string>(apiKeySecret("k1")).data,
    ).toBe("");
  });

  it("explains a secret that is no longer there", async () => {
    renderSettingsPage(<ApiKeyCreatedPage keyId="k1" />, { client });
    expect(
      await screen.findByText(
        "API key: The key is no longer shown. Create a new key if you did not save it.",
      ),
    ).toBeTruthy();
  });
});

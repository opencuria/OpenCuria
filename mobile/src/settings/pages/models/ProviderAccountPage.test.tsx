import { Linking } from "react-native";
import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import type {
  ChatGptOAuthStatus,
  ProviderAccountInfo,
} from "@opencuria/chat-core/providerAccounts";
import { confirmAlert, mockClient, renderSettingsPage } from "../../testUtils";
import { actAsync } from "../../../ui/testing.fixtures";
import { ProviderAccountPage } from "./ProviderAccountPage";
import { providerAccountInfo } from "@opencuria/chat-core/providerAccounts";
import { account } from "./models.fixtures";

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

/** The settings a provider's account page shows; every tested one has them. */
function accountInfo(provider: string): ProviderAccountInfo {
  const info = providerAccountInfo(provider);
  if (!info) throw new Error(`Unknown provider ${provider}.`);
  return info;
}

describe("provider accounts", () => {
  const openrouter = accountInfo("openrouter");

  it("adds an account with only the provider's fields and validates the name", async () => {
    const create = jest.fn(() => Promise.resolve(account()));
    const { navigation } = renderSettingsPage(
      <ProviderAccountPage provider={openrouter} accountId={null} />,
      {
        admin: false,
        client: mockClient({
          providerAccounts: {
            list: jest.fn(() => Promise.resolve([])),
            create,
          },
        }),
      },
    );
    expect(
      screen.queryByRole("switch", { name: "Share with this organization" }),
    ).toBeNull();
    expect(screen.getByTestId("save-provider-account")).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Account name"), " Work ");
    fireEvent.changeText(screen.getByLabelText("API key"), "sk-or-secret");
    fireEvent.press(screen.getByTestId("save-provider-account"));
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith("openrouter", {
        label: "Work",
        shared: false,
        api_key: "sk-or-secret",
        base_url: "https://openrouter.ai/api/v1",
      });
    });
    await waitFor(() => {
      expect(navigation.pop).toHaveBeenCalled();
    });
  });

  it("requires a token for a new Claude Agent account", async () => {
    const create = jest.fn();
    renderSettingsPage(
      <ProviderAccountPage
        provider={accountInfo("claude-agent")}
        accountId={null}
      />,
      {
        client: mockClient({
          providerAccounts: {
            list: jest.fn(() => Promise.resolve([])),
            create,
          },
        }),
      },
    );
    // The page has loaded the existing accounts.
    fireEvent.changeText(
      await screen.findByLabelText("Account name"),
      "Claude",
    );
    fireEvent.press(screen.getByRole("radio", { name: "Subscription token" }));
    expect(screen.getByLabelText("Anthropic subscription token")).toBeTruthy();
    fireEvent.press(screen.getByTestId("save-provider-account"));
    expect(create).not.toHaveBeenCalled();
  });

  it("never offers sharing for Claude Agent accounts", async () => {
    const claude = accountInfo("claude-agent");
    renderSettingsPage(
      <ProviderAccountPage provider={claude} accountId={null} />,
      {
        client: mockClient({
          providerAccounts: { list: jest.fn(() => Promise.resolve([])) },
        }),
      },
    );
    await screen.findByLabelText("Account name");
    expect(
      screen.queryByRole("switch", { name: "Share with this organization" }),
    ).toBeNull();
  });

  it("confirms unsharing an organization account and keeps its secrets", async () => {
    const update = jest.fn(() => Promise.resolve(account()));
    renderSettingsPage(
      <ProviderAccountPage provider={openrouter} accountId="acc-1" />,
      {
        client: mockClient({
          providerAccounts: {
            list: jest.fn(() =>
              Promise.resolve([account({ scope: "organization" })]),
            ),
            update,
          },
        }),
      },
    );
    const toggle = await screen.findByRole("switch", {
      name: "Share with this organization",
    });
    fireEvent.press(toggle);
    const alert = confirmAlert("Unshare");
    fireEvent.press(screen.getByTestId("save-provider-account"));
    await alert.press();
    expect(update).toHaveBeenCalledWith("openrouter", "acc-1", {
      label: "Work",
      shared: false,
      api_key: "",
      base_url: "https://openrouter.ai/api/v1",
    });
  });

  it("connects ChatGPT with the device code and reports a denied login", async () => {
    jest.useFakeTimers();
    const statuses: ChatGptOAuthStatus[] = [
      { account_id: "", status: "pending" },
      { account_id: "", status: "denied" },
    ];
    const startChatGptOAuth = jest.fn(() =>
      Promise.resolve({
        flow_id: "flow-1",
        user_code: "ABCD-1234",
        verification_url: "https://auth.openai.com/device",
        interval: 2,
        expires_in: 600,
      }),
    );
    const chatGptOAuthStatus = jest.fn(() => {
      const next = statuses.shift();
      return next ? Promise.resolve(next) : Promise.reject(new Error("done"));
    });
    const openURL = jest.spyOn(Linking, "openURL").mockResolvedValue(true);
    renderSettingsPage(
      <ProviderAccountPage
        provider={accountInfo("chatgpt")}
        accountId={null}
      />,
      {
        client: mockClient({
          providerAccounts: {
            list: jest.fn(() => Promise.resolve([])),
            startChatGptOAuth,
            chatGptOAuthStatus,
            cancelChatGptOAuth: jest.fn(() => Promise.resolve()),
          },
        }),
      },
    );
    expect(screen.queryByTestId("save-provider-account")).toBeNull();
    fireEvent.changeText(screen.getByLabelText("Account name"), "Plus");
    await actAsync(() => {
      fireEvent.press(screen.getByTestId("connect-chatgpt"));
    });
    expect(startChatGptOAuth).toHaveBeenCalledWith({
      label: "Plus",
      shared: false,
    });
    expect(screen.getByText("Code: ABCD-1234")).toBeTruthy();
    fireEvent.press(
      screen.getByRole("button", { name: "Open authorization page" }),
    );
    expect(openURL).toHaveBeenCalledWith("https://auth.openai.com/device");
    await actAsync(() => {
      jest.advanceTimersByTime(2000);
    });
    await actAsync(() => {
      jest.advanceTimersByTime(2000);
    });
    expect(chatGptOAuthStatus).toHaveBeenCalledTimes(2);
    expect(
      screen.getByText("Authorization was denied. Try again when ready."),
    ).toBeTruthy();
    expect(screen.getByTestId("connect-chatgpt")).toBeTruthy();
    openURL.mockRestore();
    jest.useRealTimers();
  });
});

import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import type {
  ProviderConfig,
  ProviderConfigInput,
} from "@opencuria/client/types/harness";
import { mockClient, pushedChoice, renderSettingsPage } from "../../testUtils";
import { ProvidersPage } from "./ProvidersPage";
import { account, catalog, model } from "./models.fixtures";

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

/** The stored provider config after saving `input`, as the server echoes it. */
function echoProviderConfig(
  input: ProviderConfigInput,
): Promise<ProviderConfig> {
  return Promise.resolve({
    small_model: input.small_model ?? "",
    small_effort: input.small_effort ?? "",
    speech_model: input.speech_model ?? "",
    voice_cleanup_model: input.voice_cleanup_model ?? "",
  });
}

describe("provider & models", () => {
  function providersClient(saveDefaultConfig = jest.fn(echoProviderConfig)) {
    return mockClient({
      providerAccounts: {
        list: jest.fn(() =>
          Promise.resolve([
            account(),
            account({
              id: "acc-2",
              provider: "chatgpt",
              label: "Plus",
              is_active: false,
            }),
          ]),
        ),
      },
      harness: {
        listEngineModels: jest.fn((engine: string) =>
          Promise.resolve(
            engine === "native" ? catalog : [model("claude/opus", "claude")],
          ),
        ),
        getDefaultConfig: jest.fn(() =>
          Promise.reject(
            Object.assign(new Error("Provider config not found"), {
              status: 404,
            }),
          ),
        ),
        saveDefaultConfig,
      },
      agentSettings: {
        getVoiceSettings: jest.fn(() =>
          Promise.reject(new Error("Voice unavailable")),
        ),
      },
    });
  }

  it("summarizes every provider's accounts and catalog models", async () => {
    renderSettingsPage(<ProvidersPage />, { client: providersClient() });
    expect(
      await screen.findByRole("link", {
        name: "OpenRouter, Work · Personal, 2 models",
      }),
    ).toBeTruthy();
    expect(
      screen.getByRole("link", {
        name: "OpenAI ChatGPT, 1 account · None selected, 1 models",
      }),
    ).toBeTruthy();
    expect(
      screen.getByRole("link", {
        name: /^Claude Agent, Run the Claude Agent harness in your workspace/,
      }),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "Couldn’t load speech models. You can enter a model ID manually.",
      ),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("chooses the small model, snaps its effort and saves automatically", async () => {
    const saveDefaultConfig = jest.fn(echoProviderConfig);
    const { navigation } = renderSettingsPage(<ProvidersPage />, {
      client: providersClient(saveDefaultConfig),
    });
    fireEvent.press(await screen.findByRole("button", { name: "Model, None" }));
    const choice = pushedChoice(navigation);
    expect(choice.groups.map((group) => group.title)).toEqual([
      undefined,
      "OpenRouter",
      "ChatGPT",
    ]);
    act(() => {
      choice.onSelect("openrouter/gpt-mini");
    });
    expect(
      screen.getByRole("button", { name: "Model, gpt-mini" }),
    ).toBeTruthy();
    await waitFor(() => {
      expect(saveDefaultConfig).toHaveBeenCalledWith({
        small_model: "openrouter/gpt-mini",
        small_effort: "medium",
        speech_model: "",
        voice_cleanup_model: "",
      });
    });
    fireEvent.press(screen.getByRole("button", { name: "High" }));
    await waitFor(() => {
      expect(saveDefaultConfig).toHaveBeenLastCalledWith(
        expect.objectContaining({ small_effort: "high" }),
      );
    });
  });
});

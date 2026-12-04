import { Linking } from "react-native";
import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import type { ProviderModel } from "@opencuria/chat-core/harnessModels";
import type { AgentConfig } from "@opencuria/chat-core/harnessAgents";
import type {
  ChatGptOAuthStatus,
  ProviderAccount,
  ProviderAccountInfo,
} from "@opencuria/chat-core/providerAccounts";
import type {
  ComputerUseConfig,
  ProviderConfig,
  ProviderConfigInput,
  SubagentConfig,
} from "@opencuria/client/types/harness";
import type { OpenCuriaClient } from "@opencuria/client/client";
import {
  confirmAlert,
  mockClient,
  pushedChoice,
  renderSettingsPage,
} from "../../testUtils";
import { actAsync } from "../../../ui/testing.fixtures";
import { AgentsPage } from "./AgentsPage";
import { ProviderAccountPage } from "./ProviderAccountPage";
import { ProvidersPage } from "./ProvidersPage";
import { providerAccountInfo } from "@opencuria/chat-core/providerAccounts";
import { buildProviderAccount } from "@opencuria/chat-core/providerAccounts.fixtures";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";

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

const model = (
  id: string,
  provider: string,
  efforts: string[] = [],
): ProviderModel =>
  buildProviderModel({
    id,
    name: id.split("/").at(-1) ?? id,
    provider,
    reasoning_efforts: efforts,
    default_effort: efforts[1] ?? "",
    supports_tools: true,
    context_length: 128000,
    max_output_tokens: 8000,
  });
const catalog = [
  model("openrouter/gpt-mini", "openrouter", ["low", "medium", "high"]),
  model("openrouter/claude-sonnet", "openrouter", ["low", "high"]),
  model("chatgpt/gpt-5", "chatgpt"),
];
const account = (overrides: Partial<ProviderAccount> = {}): ProviderAccount =>
  buildProviderAccount({
    id: "acc-1",
    label: "Work",
    api_key_hint: "••••abcd",
    base_url: "https://openrouter.ai/api/v1",
    ...overrides,
  });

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

  it("requires a token for a new Claude Agent account", () => {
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
    fireEvent.changeText(screen.getByLabelText("Account name"), "Claude");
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

describe("agents", () => {
  const configs: AgentConfig[] = [
    {
      agent: "build",
      mode: "primary",
      description: "",
      model: "openrouter/claude-sonnet",
      effort: "high",
      inherit_model: false,
      effort_strategy: "fixed",
    },
    {
      agent: "plan",
      mode: "primary",
      description: "",
      model: "openrouter/gpt-mini",
      effort: "",
      inherit_model: false,
      effort_strategy: "fixed",
    },
  ];

  function agentsClient(
    overrides: Partial<
      Pick<OpenCuriaClient["harness"], "saveAgentConfigs"> &
        Pick<
          OpenCuriaClient["agentSettings"],
          "saveSubagentConfig" | "saveComputerUseConfig"
        >
    > = {},
  ) {
    return mockClient({
      harness: {
        listAgentConfigs: jest.fn(() => Promise.resolve(configs)),
        listEngineModels: jest.fn(() => Promise.resolve(catalog)),
        saveAgentConfigs:
          overrides.saveAgentConfigs ?? jest.fn(() => Promise.resolve(configs)),
      },
      agentSettings: {
        getSubagentConfig: jest.fn(() => Promise.resolve({ max_depth: 2 })),
        saveSubagentConfig:
          overrides.saveSubagentConfig ??
          jest.fn((input: SubagentConfig) => Promise.resolve(input)),
        getComputerUseConfig: jest.fn(() =>
          Promise.resolve({
            max_steps: 15,
            enable_recording: false,
            screenshot_max_dimension: 2400,
          }),
        ),
        saveComputerUseConfig:
          overrides.saveComputerUseConfig ??
          jest.fn((input: Partial<ComputerUseConfig>) =>
            Promise.resolve({
              max_steps: 15,
              enable_recording: false,
              screenshot_max_dimension: 2400,
              ...input,
            }),
          ),
      },
    });
  }

  it("saves only the changed agent with a snapped effort", async () => {
    const saveAgentConfigs = jest.fn(() => Promise.resolve(configs));
    const { navigation, environment } = renderSettingsPage(<AgentsPage />, {
      client: agentsClient({ saveAgentConfigs }),
    });
    fireEvent.press(await screen.findByTestId("build-model"));
    const choice = pushedChoice(navigation);
    expect(choice.groups[0]?.title).toBe("OpenRouter");
    act(() => {
      choice.onSelect("openrouter/gpt-mini");
    });
    await waitFor(() => {
      expect(saveAgentConfigs).toHaveBeenCalledWith([
        {
          agent: "build",
          model: "openrouter/gpt-mini",
          effort: "high",
          inherit_model: false,
          effort_strategy: "fixed",
        },
      ]);
    });
    expect(environment.onCatalogChanged).toHaveBeenCalled();
  });

  it("rejects an out-of-range Computer Use limit and saves valid changes only", async () => {
    const saveComputerUseConfig = jest.fn((input: Partial<ComputerUseConfig>) =>
      Promise.resolve({
        max_steps: 15,
        enable_recording: true,
        screenshot_max_dimension: 2400,
        ...input,
      }),
    );
    renderSettingsPage(<AgentsPage />, {
      client: agentsClient({ saveComputerUseConfig }),
    });
    fireEvent.changeText(await screen.findByLabelText("Step limit"), "5000");
    expect(screen.getByText("Enter a step limit from 1 to 1000.")).toBeTruthy();
    fireEvent.changeText(screen.getByLabelText("Step limit"), "40");
    fireEvent.press(
      screen.getByRole("switch", { name: "Record desktop sessions" }),
    );
    await waitFor(() => {
      expect(saveComputerUseConfig).toHaveBeenCalledWith({
        max_steps: 40,
        enable_recording: true,
      });
    });
  });
});

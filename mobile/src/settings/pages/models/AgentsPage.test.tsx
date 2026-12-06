import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import type { AgentConfig } from "@opencuria/chat-core/harnessAgents";
import type {
  ComputerUseConfig,
  SubagentConfig,
} from "@opencuria/client/types/harness";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { mockClient, pushedChoice, renderSettingsPage } from "../../testUtils";
import { AgentsPage } from "./AgentsPage";
import { catalog } from "./models.fixtures";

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

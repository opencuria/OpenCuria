import { fireEvent, screen } from "@testing-library/react-native";
import type { SettingsChoice } from "../SettingsContext";
import { mockClient, renderSettingsPage } from "../testUtils";
import { ChoicePage } from "./ChoicePage";

function choice(overrides: Partial<SettingsChoice> = {}): SettingsChoice {
  return {
    title: "Model",
    value: "gpt-5",
    groups: [
      {
        title: "OpenAI",
        options: [
          { value: "gpt-5", label: "GPT-5", subtitle: "Smart" },
          { value: "gpt-5-mini", label: "GPT-5 mini", disabled: true },
        ],
      },
      { title: "Anthropic", options: [{ value: "opus", label: "Opus" }] },
      { options: [{ value: "", label: "Default" }] },
    ],
    onSelect: jest.fn(),
    searchPlaceholder: "Search models",
    footer: "Models of the connected accounts.",
    emptyText: "Connect a provider first.",
    ...overrides,
  };
}
const client = mockClient({});

describe("ChoicePage", () => {
  it("marks the current value and goes back with the picked one", () => {
    const picked = choice();
    const { navigation } = renderSettingsPage(<ChoicePage choice={picked} />, {
      client,
    });
    expect(screen.getByRole("button", { name: "GPT-5, Smart" })).toBeSelected();
    expect(screen.getByRole("button", { name: "GPT-5 mini" })).toBeDisabled();
    expect(screen.getByText("Models of the connected accounts.")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Opus" }));
    expect(picked.onSelect).toHaveBeenCalledWith("opus");
    expect(navigation.pop).toHaveBeenCalled();
    fireEvent.press(screen.getByTestId("choice-none"));
    expect(picked.onSelect).toHaveBeenLastCalledWith("");
  });

  it("searches labels, subtitles and values and hides empty groups", () => {
    renderSettingsPage(<ChoicePage choice={choice()} />, { client });
    fireEvent.changeText(screen.getByLabelText("Search models"), "SMART  ");
    expect(screen.getByRole("button", { name: "GPT-5, Smart" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Opus" })).toBeNull();
    expect(screen.queryByText("Anthropic")).toBeNull();
    fireEvent.changeText(screen.getByLabelText("Search models"), "opus");
    expect(screen.getByRole("button", { name: "Opus" })).toBeTruthy();
    fireEvent.changeText(screen.getByLabelText("Search models"), "llama");
    expect(screen.getByText("No results")).toBeTruthy();
    expect(screen.getByText("Nothing matches “llama”.")).toBeTruthy();
  });

  it("explains an empty list and has no search without a placeholder", () => {
    const plain = choice({ groups: [{ options: [] }] });
    delete plain.searchPlaceholder;
    renderSettingsPage(<ChoicePage choice={plain} />, { client });
    expect(screen.getByText("Nothing to choose")).toBeTruthy();
    expect(screen.getByText("Connect a provider first.")).toBeTruthy();
    expect(screen.queryByLabelText("Search models")).toBeNull();
  });
});

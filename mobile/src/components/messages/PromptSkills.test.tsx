import { render, screen } from "@testing-library/react-native";
import type { MessageSkill } from "@opencuria/chat-core/messageSkills";
import { ThemeProvider } from "../../ui/theme";
import { PromptSkills } from "./PromptSkills";

type Fixtures = typeof import("../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").lucideIconViews(),
);

function show(skills: MessageSkill[]): void {
  render(
    <ThemeProvider>
      <PromptSkills skills={skills} testID="skills" />
    </ThemeProvider>,
  );
}

describe("PromptSkills", () => {
  it("names every skill, also for a screen reader", () => {
    show([
      { id: "b", name: "Code review" },
      { id: "a", name: "Release checklist" },
    ]);
    expect(screen.getByTestId("skills")).toHaveTextContent(
      "Code reviewRelease checklist",
    );
    expect(screen.getByLabelText("Skill Code review")).toBeTruthy();
    expect(screen.getByLabelText("Skill Release checklist")).toBeTruthy();
  });

  it("shows nothing without skills", () => {
    show([]);
    expect(screen.queryByTestId("skills")).toBeNull();
  });
});

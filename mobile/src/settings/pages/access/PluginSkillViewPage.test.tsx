import { screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { PluginSkillViewPage } from "./PluginSkillViewPage";
import { plugin } from "./plugins.fixtures";

const client = mockClient({
  plugins: { list: jest.fn(() => Promise.resolve([plugin()])) },
});

describe("PluginSkillViewPage", () => {
  it("shows a skill's description and instructions", async () => {
    renderSettingsPage(<PluginSkillViewPage pluginId="p1" skillId="k1" />, {
      client,
    });
    expect(
      await screen.findByText("Instructions: Use the browser."),
    ).toBeTruthy();
    expect(screen.getByText("Opens and reads web pages.")).toBeTruthy();
    expect(screen.getByText("Basics")).toBeTruthy();
  });

  it("says a skill that is gone no longer exists", async () => {
    renderSettingsPage(<PluginSkillViewPage pluginId="p1" skillId="gone" />, {
      client,
    });
    expect(
      await screen.findByText("Instructions: This skill no longer exists."),
    ).toBeTruthy();
    expect(screen.getByText("Skill")).toBeTruthy();
  });
});

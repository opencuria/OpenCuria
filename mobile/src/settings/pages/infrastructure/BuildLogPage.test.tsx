import { screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { BuildLogPage } from "./BuildLogPage";

describe("BuildLogPage", () => {
  it("shows the latest output of a definition's build on a runner", async () => {
    const runnerBuildLog = jest.fn(() =>
      Promise.resolve({ build_log: "Step 3/9: apt-get install git" }),
    );
    renderSettingsPage(<BuildLogPage definitionId="d1" runnerId="r1" />, {
      client: mockClient({ images: { runnerBuildLog } }),
    });
    expect(
      await screen.findByText("Latest output: Step 3/9: apt-get install git"),
    ).toBeTruthy();
    expect(runnerBuildLog).toHaveBeenCalledWith("d1", "r1");
  });

  it("explains a log that could not load", async () => {
    const runnerBuildLog = jest.fn(() =>
      Promise.reject(new Error("Runner offline")),
    );
    renderSettingsPage(<BuildLogPage definitionId="d1" runnerId="r1" />, {
      client: mockClient({ images: { runnerBuildLog } }),
    });
    expect(await screen.findByText("Couldn’t load build log")).toBeTruthy();
    expect(screen.getByText("Runner offline")).toBeTruthy();
  });
});

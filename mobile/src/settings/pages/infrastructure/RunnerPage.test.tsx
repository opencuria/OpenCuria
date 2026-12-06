import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { RunnerPage } from "./RunnerPage";
import { buildRunnerBuild } from "@opencuria/client/types/images.fixtures";
import {
  buildDeletionRequest,
  buildRunnerSystemMetrics,
} from "@opencuria/client/types/runners.fixtures";
import { runner, storage } from "./infrastructure.fixtures";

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

describe("runners", () => {
  it("rebuilds the current generation and cancels a pending deletion", async () => {
    const updateRunnerBuild = jest.fn(() =>
      Promise.resolve(buildRunnerBuild()),
    );
    const cancel = jest.fn(() => Promise.resolve(buildDeletionRequest()));
    const { navigation } = renderSettingsPage(<RunnerPage runnerId="r1" />, {
      client: mockClient({
        runners: {
          list: jest.fn(() => Promise.resolve([runner])),
          latestMetrics: jest.fn(() =>
            Promise.resolve(
              buildRunnerSystemMetrics({
                runner_id: "r1",
                timestamp: new Date().toISOString(),
                cpu_usage_percent: 95,
                ram_used_bytes: 1,
                ram_total_bytes: 4,
                disk_used_bytes: 1,
                disk_total_bytes: 2,
              }),
            ),
          ),
          storage: jest.fn(() => Promise.resolve(storage)),
        },
        images: { updateRunnerBuild },
        deletions: { cancel },
      }),
    });
    fireEvent.press(
      await screen.findByRole("button", {
        name: "Actions for Python · v2",
      }),
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Build new generation" }),
    );
    await waitFor(() => {
      expect(updateRunnerBuild).toHaveBeenCalledWith("d1", "r1", {
        action: "rebuild",
      });
    });
    fireEvent.press(
      screen.getByRole("button", {
        name: "Actions for node-dev v1 · Deletion waiting",
      }),
    );
    fireEvent.press(screen.getByRole("button", { name: "Cancel request" }));
    await waitFor(() => {
      expect(cancel).toHaveBeenCalledWith("del-1");
    });
    fireEvent.press(
      screen.getByRole("button", {
        name: "Actions for node-dev v1 · Deletion waiting",
      }),
    );
    fireEvent.press(screen.getByRole("button", { name: "Check status" }));
    expect(navigation.push).toHaveBeenCalledWith("runner-operation:op-1");
  });
});

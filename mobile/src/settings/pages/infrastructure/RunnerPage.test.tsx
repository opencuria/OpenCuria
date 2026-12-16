import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { ApiRequestError } from "@opencuria/client/api";
import type {
  Runner,
  RunnerUpdateInput,
} from "@opencuria/client/types/runners";
import { confirmAlert, mockClient, renderSettingsPage } from "../../testUtils";
import { RunnerPage } from "./RunnerPage";
import { buildRunnerBuild } from "@opencuria/client/types/images.fixtures";
import {
  buildDeletionRequest,
  buildRunnerSystemMetrics,
} from "@opencuria/client/types/runners.fixtures";
import { instanceRunner, runner, storage } from "./infrastructure.fixtures";

const mockToasts: unknown[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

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

describe("instance runners", () => {
  const instanceAdmin = { isInstanceAdmin: true };

  function runnerPage(
    listed: Runner,
    options: {
      update?: jest.Mock;
      environment?: { isInstanceAdmin: boolean };
    } = {},
  ) {
    const storageLoad = jest.fn(() => Promise.resolve(storage));
    const update =
      options.update ??
      jest.fn((id: string, patch: RunnerUpdateInput) =>
        Promise.resolve({
          ...listed,
          id,
          organization_id: patch.instance ? null : "org-1",
        }),
      );
    const view = renderSettingsPage(<RunnerPage runnerId={listed.id} />, {
      client: mockClient({
        runners: {
          list: jest.fn(() => Promise.resolve([listed])),
          latestMetrics: jest.fn(() => Promise.resolve(null)),
          storage: storageLoad,
          update,
        },
      }),
      environment: options.environment ?? {},
    });
    return { ...view, storageLoad, update };
  }

  beforeEach(() => {
    mockToasts.length = 0;
  });

  it("shows an org admin an instance runner's connection only", async () => {
    const { storageLoad } = runnerPage(instanceRunner);
    expect(await screen.findByText("Serves: All organizations")).toBeTruthy();
    expect(screen.getByText(/^Connection: Online/)).toBeTruthy();
    expect(screen.queryByText("QEMU limits")).toBeNull();
    expect(screen.queryByText("Refresh inventory")).toBeNull();
    expect(screen.queryByTestId("runner-scope")).toBeNull();
    expect(storageLoad).not.toHaveBeenCalled();
  });

  it("lets an instance admin share the organization's runner with all", async () => {
    const { update, storageLoad } = runnerPage(runner, {
      environment: instanceAdmin,
    });
    const share = await screen.findByRole("button", {
      name: "Share with all organizations",
    });
    expect(screen.getByText("QEMU limits")).toBeTruthy();
    const confirm = confirmAlert("Share");
    fireEvent.press(share);
    await confirm.press();
    await waitFor(() => {
      expect(update).toHaveBeenCalledWith("r1", { instance: true });
    });
    // The page now shows the runner as the instance's, and still manages it.
    expect(
      await screen.findByRole("button", { name: "Move to this organization" }),
    ).toBeTruthy();
    expect(screen.getByText("Serves: All organizations")).toBeTruthy();
    expect(screen.getByText("QEMU limits")).toBeTruthy();
    expect(storageLoad).toHaveBeenCalled();
    expect(mockToasts).toContainEqual(
      expect.objectContaining({
        title: "Runner shared with all organizations",
        tone: "success",
      }),
    );
  });

  it("tells why an instance runner cannot move to this organization", async () => {
    const update = jest.fn(() =>
      Promise.reject(
        new ApiRequestError(
          409,
          "Other organizations still use this runner.",
          "runner_in_use",
        ),
      ),
    );
    runnerPage(instanceRunner, { update, environment: instanceAdmin });
    const move = await screen.findByRole("button", {
      name: "Move to this organization",
    });
    const confirm = confirmAlert("Move");
    fireEvent.press(move);
    await confirm.press();
    await waitFor(() => {
      expect(mockToasts).toContainEqual(
        expect.objectContaining({
          message: "Other organizations still use this runner.",
          tone: "error",
        }),
      );
    });
    expect(update).toHaveBeenCalledWith("r3", { instance: false });
    expect(screen.getByText("Serves: All organizations")).toBeTruthy();
  });
});

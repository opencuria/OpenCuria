import {
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react-native";
import type { Runner } from "@opencuria/client/types/runners";
import { buildRunnerSystemMetrics } from "@opencuria/client/types/runners.fixtures";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { runner } from "./infrastructure.fixtures";
import { RunnerLimitsPage } from "./RunnerLimitsPage";

const mockToasts: unknown[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

function limitsPage(
  update: jest.Mock = jest.fn((id: string, patch: Partial<Runner>) =>
    Promise.resolve({ ...runner, ...patch, id }),
  ),
  list: jest.Mock = jest.fn(() => Promise.resolve([runner])),
) {
  const latestMetrics = jest.fn(() =>
    Promise.resolve(
      buildRunnerSystemMetrics({ disk_total_bytes: 1000 * 1024 ** 3 }),
    ),
  );
  const view = renderSettingsPage(<RunnerLimitsPage runnerId="r1" />, {
    client: mockClient({ runners: { list, update, latestMetrics } }),
  });
  return { ...view, update };
}
const row = (id: string) => within(screen.getByTestId(id));
const press = (rowId: string, button: string) => {
  fireEvent.press(row(rowId).getByRole("button", { name: button }));
};

beforeEach(() => {
  mockToasts.length = 0;
});

describe("RunnerLimitsPage", () => {
  it("shows the stored ranges and caps with the host's capacity", async () => {
    limitsPage();
    expect(await screen.findByText("Default: 50 GiB")).toBeTruthy();
    expect(row("vcpus-default").getByText("Default: 2 vCPU")).toBeTruthy();
    expect(row("disk-cap").getByText("Total: 500 GiB")).toBeTruthy();
    // vCPU and memory are unlimited, storage has its total.
    const [vcpus, memory, disk] = screen.getAllByRole("switch", {
      name: "Unlimited",
    });
    expect(vcpus).toBeChecked();
    expect(memory).toBeChecked();
    expect(disk).not.toBeChecked();
    expect(
      await screen.findByText(
        "Stopped workspaces and retained disks also count. Host: 1000 GiB.",
      ),
    ).toBeTruthy();
    // The vCPU cap names no host total: workspaces may share cores.
    expect(screen.queryByText(/Host: \d+ vCPU/)).toBeNull();
  });

  it("keeps a range consistent and saves all limits", async () => {
    const { update, navigation, environment } = limitsPage();
    await screen.findByText("Default: 50 GiB");
    press("vcpus-min", "Increase Minimum");
    press("vcpus-min", "Increase Minimum");
    // Raising the minimum to 3 pushes the default of 2 up.
    expect(row("vcpus-default").getByText("Default: 3 vCPU")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(navigation.pop).toHaveBeenCalled();
    });
    expect(update).toHaveBeenCalledWith(
      "r1",
      expect.objectContaining({
        qemu_min_vcpus: 3,
        qemu_default_vcpus: 3,
        qemu_max_active_disk_size_gb: 500,
        qemu_max_active_vcpus: null,
      }),
    );
    expect(
      environment.resources
        .get<Runner[]>("runners")
        .data?.find((entry) => entry.id === "r1")?.qemu_min_vcpus,
    ).toBe(3);
    expect(mockToasts).toEqual([
      {
        title: "Runner updated",
        message: "QEMU limits and defaults were saved.",
        tone: "success",
      },
    ]);
  });

  it("keeps the default within the range", async () => {
    limitsPage();
    await screen.findByText("Default: 50 GiB");
    for (let step = 0; step < 6; step += 1)
      press("disk-default", "Decrease Default");
    expect(row("disk-default").getByText("Default: 20 GiB")).toBeTruthy();
    expect(
      row("disk-default").getByRole("button", { name: "Decrease Default" }),
    ).toBeDisabled();
  });

  it("caps a resource from its default when Unlimited is turned off", async () => {
    const { update } = limitsPage();
    await screen.findByText("Default: 50 GiB");
    const [vcpus] = screen.getAllByRole("switch", { name: "Unlimited" });
    if (!vcpus) throw new Error("No vCPU cap.");
    fireEvent.press(vcpus);
    expect(row("vcpus-cap").getByText("Total: 2 vCPU")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(update).toHaveBeenCalledWith(
        "r1",
        expect.objectContaining({ qemu_max_active_vcpus: 2 }),
      );
    });
  });

  it("stays on the page when saving fails", async () => {
    const { navigation } = limitsPage(
      jest.fn(() => Promise.reject(new Error(""))),
    );
    await screen.findByText("Default: 50 GiB");
    fireEvent.press(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(mockToasts).toEqual([
        {
          title: "Update failed",
          message: "Failed to update runner limits.",
          tone: "error",
        },
      ]);
    });
    expect(navigation.pop).not.toHaveBeenCalled();
  });

  it("says a runner that is gone no longer exists", async () => {
    limitsPage(
      undefined,
      jest.fn(() => Promise.resolve([])),
    );
    expect(await screen.findByText("Runner unavailable")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("offers a retry when the runners could not load", async () => {
    limitsPage(
      undefined,
      jest.fn(() => Promise.reject(new Error("Offline"))),
    );
    expect(await screen.findByText("Couldn’t load runner limits")).toBeTruthy();
  });
});

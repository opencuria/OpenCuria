import type { RunnerActivity } from "@opencuria/client/types/runners";
import {
  buildRunner,
  buildRunnerStorage,
  buildRunnerSystemMetrics,
  buildStorageGeneration,
  buildStorageRuntime,
  buildStorageWorkspace,
} from "@opencuria/client/types/runners.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import { pressRow, rowIds, rowOfKind } from "../../../ui/formRows.fixtures";
import {
  activitySections,
  imageSections,
  inventorySection,
  resourceSections,
  scanFinished,
  type InventoryState,
  type RunnerHandlers,
} from "./runnerSections";

const GIB = 1024 ** 3;
const now = () => new Date().toISOString();

function handlers(overrides: Partial<RunnerHandlers> = {}): RunnerHandlers {
  return {
    runner: buildRunner({ id: "r1", name: "Office" }),
    workspaces: [],
    push: jest.fn(),
    cancelDeletion: jest.fn(),
    rebuild: jest.fn(),
    openWorkspace: jest.fn(),
    ...overrides,
  };
}

const activity = (overrides: Partial<RunnerActivity>): RunnerActivity => ({
  id: "a1",
  kind: "operation",
  title: "Recreate",
  target_name: "api",
  state: "active",
  outcome: "",
  summary: "Running",
  diagnostic: "",
  operation_ids: [],
  created_at: now(),
  ...overrides,
});

describe("scanFinished", () => {
  const requested = "2026-12-07T10:00:00Z";
  const runtime = (received_at: string | null, fresh = true) =>
    buildStorageRuntime({ received_at, fresh });

  it("is finished once every runtime sent a fresh inventory after the request", () => {
    const storage = buildRunnerStorage({
      runtimes: [
        runtime("2026-12-07T10:00:05Z"),
        runtime("2026-12-07T10:01:00Z"),
      ],
    });
    expect(scanFinished(storage, requested)).toBe(true);
  });

  it("waits for older, stale or partial inventories", () => {
    expect(scanFinished(undefined, requested)).toBe(false);
    expect(
      scanFinished(
        buildRunnerStorage({ runtimes: [runtime("2026-12-07T10:00:00Z")] }),
        requested,
      ),
    ).toBe(false);
    expect(
      scanFinished(
        buildRunnerStorage({
          runtimes: [runtime("2026-12-07T10:05:00Z", false)],
        }),
        requested,
      ),
    ).toBe(false);
    expect(
      scanFinished(
        buildRunnerStorage({ runtimes: [runtime(null)] }),
        requested,
      ),
    ).toBe(false);
    expect(
      scanFinished(
        buildRunnerStorage({
          latest_complete: false,
          runtimes: [runtime("2026-12-07T10:05:00Z")],
        }),
        requested,
      ),
    ).toBe(false);
  });
});

describe("resourceSections", () => {
  it("shows CPU, memory and storage gauges colored by load", () => {
    const [section] = resourceSections(
      buildRunnerSystemMetrics({
        timestamp: now(),
        cpu_usage_percent: 91.5,
        ram_used_bytes: 3 * GIB,
        ram_total_bytes: 4 * GIB,
        disk_used_bytes: 0,
        disk_total_bytes: 0,
      }),
    );
    expect(section?.footer).toBe("Host sample · Just now");
    expect(rowOfKind(section?.rows, "cpu", "gauge")).toMatchObject({
      value: 0.915,
      valueLabel: "92%",
      tone: "danger",
    });
    expect(rowOfKind(section?.rows, "ram", "gauge")).toMatchObject({
      value: 0.75,
      valueLabel: "3.0 GiB of 4.0 GiB",
      tone: "warning",
    });
    expect(rowOfKind(section?.rows, "disk", "gauge")).toMatchObject({
      value: 0,
      tone: "default",
    });
  });

  it("shows nothing without a sample", () => {
    expect(resourceSections(null)).toEqual([]);
  });
});

describe("inventorySection", () => {
  function state(overrides: Partial<InventoryState> = {}): InventoryState {
    return {
      storage: {
        data: buildRunnerStorage({
          runtimes: [
            buildStorageRuntime({
              collected_at: now(),
              filesystems: [
                {
                  path: "/var/lib/opencuria",
                  used_bytes: GIB,
                  capacity_bytes: 2 * GIB,
                  available_bytes: GIB,
                  filesystem_id: null,
                },
              ],
            }),
          ],
        }),
        error: null,
        loading: false,
        reload: jest.fn(() => Promise.resolve()),
      },
      scanning: false,
      busy: null,
      online: true,
      refresh: jest.fn(),
      ...overrides,
    };
  }

  it("shows each filesystem's usage and refreshes the inventory", () => {
    const inventory = state();
    const section = inventorySection(inventory);
    expect(section.footer).toBe(
      "Complete inventory · collected just now. Image sizes are not filesystem usage.",
    );
    expect(rowOfKind(section.rows, "filesystem-0", "gauge")).toMatchObject({
      label: "/var/lib/opencuria",
      value: 0.5,
    });
    expect(
      rowOfKind(section.rows, "refresh-inventory", "button"),
    ).toMatchObject({
      title: "Refresh inventory",
      busy: false,
      disabled: false,
    });
    pressRow(section.rows, "refresh-inventory");
    expect(inventory.refresh).toHaveBeenCalledTimes(1);
  });

  it("waits for a queued scan and refuses a scan while offline or busy", () => {
    const queued = inventorySection(state({ scanning: true }));
    expect(queued.footer).toBe(
      "Scan queued · waiting for a new complete inventory.",
    );
    expect(rowOfKind(queued.rows, "refresh-inventory", "button")).toMatchObject(
      {
        title: "Scan queued",
        busy: true,
        disabled: true,
      },
    );
    expect(
      rowOfKind(
        inventorySection(state({ online: false })).rows,
        "refresh-inventory",
        "button",
      ).disabled,
    ).toBe(true);
    expect(
      rowOfKind(
        inventorySection(state({ busy: "scan" })).rows,
        "refresh-inventory",
        "button",
      ),
    ).toMatchObject({ busy: true, disabled: true });
  });

  it("names a partial inventory and shows a failed load with Retry", () => {
    const base = state();
    const partial = inventorySection(
      state({
        storage: {
          ...base.storage,
          data: buildRunnerStorage({ latest_complete: false }),
          error: "Runner offline",
        },
      }),
    );
    expect(partial.footer).toBe(
      "Partial or unavailable inventory. Image sizes are not filesystem usage.",
    );
    expect(rowIds(partial.rows)).toEqual([
      "inventory-error",
      "inventory-retry",
      "refresh-inventory",
    ]);
    pressRow(partial.rows, "inventory-retry");
    expect(base.storage.reload).toHaveBeenCalledTimes(1);
    expect(
      inventorySection(state({ storage: { ...base.storage, data: undefined } }))
        .footer,
    ).toBeUndefined();
  });
});

describe("activitySections", () => {
  it("groups activities by state, attention first", () => {
    const sections = activitySections(
      [
        activity({ id: "h", state: "history" }),
        activity({ id: "x", state: "attention", summary: "" }),
        activity({ id: "y", state: "active" }),
      ],
      handlers(),
    );
    expect(sections.map((section) => section.title)).toEqual([
      "Needs attention · 1",
      "In progress · 1",
      "History · 1",
    ]);
    expect(rowOfKind(sections, "activity-x", "item")).toMatchObject({
      title: "api · Recreate",
      subtitle: "Just now",
      subtitleTone: "warning",
      busy: false,
    });
    expect(rowOfKind(sections, "activity-y", "item").busy).toBe(true);
  });

  it("shows only the latest ten history entries", () => {
    const history = Array.from({ length: 12 }, (_, index) =>
      activity({ id: `h${String(index)}`, state: "history" }),
    );
    const [section] = activitySections(history, handlers());
    expect(section?.rows).toHaveLength(10);
    expect(section?.footer).toBe("Showing the latest 10 entries.");
    expect(
      activitySections(history.slice(0, 10), handlers())[0]?.footer,
    ).toBeUndefined();
  });

  it("cancels an open deletion request and checks each operation", () => {
    const actions = handlers();
    const deletion = activity({
      kind: "deletion",
      state: "attention",
      operation_ids: ["op-1", "op-2"],
    });
    const row = rowOfKind(
      activitySections([deletion], actions),
      "activity-a1",
      "item",
    );
    expect(row.actions?.map((action) => action.title)).toEqual([
      "Cancel request",
      "Check operation 1",
      "Check operation 2",
    ]);
    row.onAction?.("cancel");
    row.onAction?.("operation:op-2");
    expect(actions.cancelDeletion).toHaveBeenCalledWith(deletion);
    expect(actions.push).toHaveBeenCalledWith("runner-operation:op-2");
    const finished = rowOfKind(
      activitySections(
        [{ ...deletion, state: "history", operation_ids: ["op-1"] }],
        actions,
      ),
      "activity-a1",
      "item",
    );
    expect(finished.actions?.map((action) => action.title)).toEqual([
      "Check status",
    ]);
  });
});

describe("imageSections", () => {
  const current = buildStorageGeneration({
    id: "g2",
    name: "python",
    line_name: "Python",
    generation: 2,
    is_current: true,
    definition_id: "d1",
    definition_name: "Python",
    build_job_id: "b1",
    size_bytes: GIB,
    dependencies: [
      buildStorageWorkspace({ id: "w1" }),
      buildStorageWorkspace({ id: "w-other" }),
    ],
  });
  const captured = buildStorageGeneration({
    id: "c1",
    name: "node-dev",
    captured_image_id: "img",
    owner_label: "Ada",
    status: "pending_deletion",
  });
  const mine = buildWorkspace({ id: "w1", name: "api" });

  it("lists base and build images before captured ones", () => {
    const sections = imageSections(
      [captured, current],
      handlers({ workspaces: [mine] }),
    );
    expect(sections.map((section) => section.title)).toEqual([
      "Base and build images",
      "Captured images",
    ]);
    expect(rowOfKind(sections, "generation-g2", "item")).toMatchObject({
      title: "Python · v2",
      subtitle: "Python · Current default · 1.0 GiB · 2 dependents",
    });
    expect(rowOfKind(sections, "generation-c1", "item")).toMatchObject({
      title: "node-dev",
      subtitle: "Ada · Unknown · 0 dependents · pending deletion",
    });
    expect(
      imageSections([captured], handlers()).map((section) => section.title),
    ).toEqual(["Captured images"]);
  });

  it("offers the current generation's actions and opens only workspaces you chat in", () => {
    // w-other is shared with you for its web previews only.
    const previewed = buildWorkspace({ id: "w-other", access: "previews" });
    const actions = handlers({ workspaces: [mine, previewed] });
    const row = rowOfKind(
      imageSections([current], actions),
      "generation-g2",
      "item",
    );
    expect(row.actions?.map((action) => action.id)).toEqual([
      "rebuild",
      "open:w1",
      "delete",
      "delete-assignment",
    ]);
    expect(row.actions?.[1]?.title).toBe("Open api");
    row.onAction?.("rebuild");
    row.onAction?.("open:w1");
    row.onAction?.("open:w-other");
    row.onAction?.("delete");
    row.onAction?.("delete-assignment");
    expect(actions.rebuild).toHaveBeenCalledWith(current, "d1");
    expect(actions.openWorkspace).toHaveBeenCalledTimes(1);
    expect(actions.openWorkspace).toHaveBeenCalledWith(mine);
    expect(jest.mocked(actions.push).mock.calls).toEqual([
      [`deletion:image:g2:${encodeURIComponent("Python · v2")}`],
      [`deletion:assignment:b1:${encodeURIComponent("Python on Office")}`],
    ]);
  });

  it("offers nothing destructive for a generation being deleted, and no rebuild for an old one", () => {
    expect(
      rowOfKind(imageSections([captured], handlers()), "generation-c1", "item")
        .actions,
    ).toEqual([]);
    const old = { ...current, is_current: false, is_pending: true };
    const row = rowOfKind(
      imageSections([old], handlers()),
      "generation-g2",
      "item",
    );
    expect(row.subtitle).toContain("Pending");
    expect(row.actions?.map((action) => action.id)).toEqual(["delete"]);
  });
});

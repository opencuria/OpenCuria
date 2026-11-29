import { describe, expect, it } from "vitest";
import type { Workspace } from "@opencuria/client/types/workspaces";
import {
  autoStopLabel,
  formatMemory,
  groupWorkspaces,
  memoryStep,
  workspaceMenuActions,
  workspacePickerActions,
  workspaceState,
  workspaceStatus,
  workspaceStorage,
  workspaceSubtitle,
  workspaceSymbol,
  workspaceSystem,
} from "./workspacePresentation";

const GIB = 1024 ** 3;

function workspace(overrides: Partial<Workspace> = {}): Workspace {
  return {
    id: overrides.name ?? "ws",
    name: "ws",
    status: "running",
    runner_id: "runner",
    active_operation: null,
    runner_online: true,
    has_active_session: false,
    created_at: "2026-10-01T00:00:00Z",
    updated_at: "2026-10-01T00:00:00Z",
    ...overrides,
  };
}

describe("workspace list presentation", () => {
  it("groups running, stopped and unavailable workspaces and hides removed ones", () => {
    const rows = [
      workspace({ name: "zeta" }),
      workspace({
        name: "Alpha",
        active_operation: "starting",
        status: "stopped",
      }),
      workspace({ name: "idle", status: "stopped" }),
      workspace({ name: "broken", status: "failed" }),
      workspace({ name: "offline", runner_online: false }),
      workspace({ name: "gone", status: "deleted" }),
    ];
    expect(
      groupWorkspaces(rows).map((group) => [
        group.id,
        group.workspaces.map((item) => item.name),
      ]),
    ).toEqual([
      ["running", ["Alpha", "zeta"]],
      ["stopped", ["idle"]],
      ["unavailable", ["broken", "offline"]],
    ]);
    expect(groupWorkspaces(rows, { showRemoved: true }).at(-1)?.id).toBe(
      "removed",
    );
    expect(
      groupWorkspaces(rows, { query: "ZET" }).flatMap((group) =>
        group.workspaces.map((item) => item.name),
      ),
    ).toEqual(["zeta"]);
  });

  it("summarizes status, image and a storage warning in one line", () => {
    const row = workspace({
      base_image: {
        id: "v3",
        line_kind: "captured",
        line_id: "image",
        name: "node-dev",
        version: 3,
        message: "",
        status: "ready",
        latest_id: "v3",
        latest_version: 3,
        update_available: false,
      },
      disk_usage: {
        used_bytes: 46 * GIB,
        free_bytes: 4 * GIB,
        total_bytes: 51 * GIB,
        observed_at: new Date().toISOString(),
      },
    });
    expect(workspaceSubtitle(row)).toEqual({
      text: "Running · node-dev · v3 · Storage 92% full",
      tone: "warning",
    });
    expect(workspaceStorage(row)).toMatchObject({
      value: 0.92,
      label: "4.0 GiB free of 50.0 GiB",
      tone: "warning",
    });
  });

  it("offers open workspaces for a new chat, with their status when not running", () => {
    const rows = [
      workspace({ name: "zeta" }),
      workspace({ name: "Alpha", has_active_session: true }),
      workspace({ name: "idle", status: "stopped" }),
      workspace({ name: "leaving", status: "deleting" }),
      workspace({ name: "gone", status: "deleted" }),
    ];
    expect(workspacePickerActions(rows, "zeta")).toEqual([
      { id: "Alpha", title: "Alpha", subtitle: "Busy", selected: false },
      { id: "zeta", title: "zeta", subtitle: undefined, selected: true },
      { id: "idle", title: "idle", subtitle: "Stopped", selected: false },
    ]);
  });

  it("maps each state to a status dot and a symbol", () => {
    expect(workspaceStatus("running")).toBe("positive");
    expect(workspaceStatus("attention")).toBe("attention");
    expect(workspaceStatus("error")).toBe("critical");
    // Transitions show a spinner instead of a dot.
    expect(workspaceStatus("busy")).toBeUndefined();
    expect(workspaceStatus("stopped")).toBe("neutral");
    expect(workspaceStatus("offline")).toBe("neutral");
    expect(workspaceStatus("removed")).toBe("neutral");
    expect(
      workspaceStatus(workspaceState(workspace({ status: "failed" })).tone),
    ).toBe("critical");
    expect(workspaceSymbol("error")).toBe("exclamationmark.triangle");
    expect(workspaceSymbol("attention")).toBe("exclamationmark.triangle");
    expect(workspaceSymbol("running")).toBe("server.rack");
    expect(workspaceSymbol("stopped")).toBe("server.rack");
  });

  it("marks transitions and busy chats as busy", () => {
    expect(
      workspaceState(workspace({ active_operation: "stopping" })),
    ).toMatchObject({
      label: "Stopping…",
      busy: true,
      tone: "busy",
    });
    expect(
      workspaceState(workspace({ has_active_session: true })),
    ).toMatchObject({
      label: "Busy",
      busy: true,
    });
  });

  it("offers the webapp's actions and disables those the workspace cannot take", () => {
    const running = workspace();
    const actions = workspaceMenuActions(running, workspaceState(running), {
      canOpenChat: true,
    });
    expect(
      actions.map((action) => [action.id, Boolean(action.disabled)]),
    ).toEqual([
      ["open", false],
      ["stop", false],
      ["details", false],
      ["capture", false],
      ["remove", false],
    ]);
    const stopped = workspace({ status: "stopped", credentials_present: true });
    expect(
      workspaceMenuActions(stopped, workspaceState(stopped), {
        canOpenChat: true,
      })
        .filter((action) => action.disabled)
        .map((action) => action.id),
    ).toEqual(["capture"]);
  });

  it("announces an imminent idle stop and formats resources", () => {
    const now = Date.parse("2026-11-01T10:00:00Z");
    expect(
      autoStopLabel(workspace({ auto_stop_at: "2026-11-01T10:04:00Z" }), now),
    ).toBe("Stops in 4 min");
    expect(
      autoStopLabel(workspace({ auto_stop_at: "2026-11-01T11:00:00Z" }), now),
    ).toBeNull();
    expect(formatMemory(4096)).toBe("4 GiB");
    expect(formatMemory(1536)).toBe("1.5 GiB");
    expect(memoryStep(2048)).toBe(512);
    expect(memoryStep(8192)).toBe(1024);
  });

  it("shows the OS and license state of Windows workspaces only", () => {
    const windows = (activation_status: string, activation_code = "") =>
      workspaceSystem(
        workspace({
          guest_os: "windows",
          windows_license: {
            kind: "device_key",
            activation_status: activation_status as "activated",
            activation_code,
          },
        }),
      );
    expect(windows("activated")).toEqual({
      text: "Windows · Activated",
      tone: "success",
    });
    expect(windows("failed", "0xC004F074")).toEqual({
      text: "Windows · Activation failed (0xC004F074)",
      tone: "warning",
    });
    expect(windows("pending")).toEqual({
      text: "Windows · Activating…",
      tone: "accent",
    });
    expect(windows("not_activated")?.tone).toBe("muted");
    expect(
      workspaceSystem(
        workspace({ guest_os: "windows", windows_license: null }),
      ),
    ).toEqual({ text: "Windows", tone: "muted" });
    expect(workspaceSystem(workspace({ guest_os: "linux" }))).toBeNull();
    expect(workspaceSystem(workspace())).toBeNull();
  });
});

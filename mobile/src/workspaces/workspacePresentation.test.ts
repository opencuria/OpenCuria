import { describe, expect, it } from "vitest";
import type { Workspace } from "@opencuria/client/types/workspaces";
import {
  groupWorkspaces,
  workspaceMenuActions,
  workspacePickerActions,
  workspaceState,
  workspaceStorage,
  workspaceSubtitle,
  workspaceSystem,
  type WorkspaceGroup,
} from "./workspacePresentation";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";

const GIB = 1024 ** 3;

function workspace(overrides: Partial<Workspace> = {}): Workspace {
  return buildWorkspace({
    id: overrides.name ?? "ws",
    name: "ws",
    runner_id: "runner",
    created_at: "2026-10-01T00:00:00Z",
    updated_at: "2026-10-01T00:00:00Z",
    ...overrides,
  });
}

/** A group's id and the names of its workspaces. */
function groupNames(group: WorkspaceGroup): [string, string[]] {
  return [group.id, group.workspaces.map((item) => item.name)];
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
    expect(groupWorkspaces(rows).map(groupNames)).toEqual([
      ["running", ["Alpha", "zeta"]],
      ["stopped", ["idle"]],
      ["unavailable", ["broken", "offline"]],
    ]);
    expect(groupWorkspaces(rows, { showRemoved: true }).at(-1)?.id).toBe(
      "removed",
    );
    expect(
      groupWorkspaces(rows, { query: "ZET" }).flatMap(
        (group) => groupNames(group)[1],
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

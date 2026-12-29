import { describe, expect, it } from "vitest";
import type { WorkspaceAccess } from "@opencuria/chat-core/workspaceAccess";
import type { Workspace } from "@opencuria/client/types/workspaces";
import {
  availableImageUpdate,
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

const IMAGE: NonNullable<Workspace["base_image"]> = {
  id: "v3",
  line_kind: "captured",
  line_id: "image",
  name: "node-dev",
  version: 3,
  message: "",
  status: "ready",
  latest_id: "v4",
  latest_version: 4,
  update_available: false,
};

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

  it.each<[WorkspaceAccess, string[]]>([
    ["owner", ["open", "stop", "details", "capture", "reset", "remove"]],
    ["manage", ["open", "stop", "details", "reset", "remove"]],
    ["use", ["open", "details"]],
    ["previews", ["details"]],
  ])("offers %s access only the actions it allows", (access, ids) => {
    const shared = workspace({ access, base_image: IMAGE });
    const actions = workspaceMenuActions(shared, workspaceState(shared), {
      canOpenChat: true,
    });
    expect(actions.map((action) => action.id)).toEqual(ids);
    expect(actions.find((action) => action.id === "details")?.title).toBe(
      access === "owner" || access === "manage" ? "Edit workspace" : "Details",
    );
  });

  it("names who shares a workspace in place of its image", () => {
    const shared = workspace({ access: "use", base_image: IMAGE });
    expect(workspaceSubtitle(shared).text).toBe(
      "Running · Shared by Ada Lovelace",
    );
    expect(
      workspaceSubtitle(workspace({ access: "use", owner_label: " " })).text,
    ).toBe("Running · Shared with you");
  });

  it("leaves image updates and new chats to the access that takes them", () => {
    const update = { ...IMAGE, update_available: true };
    expect(
      availableImageUpdate(workspace({ base_image: update })),
    ).toMatchObject({ latest_version: 4 });
    expect(
      availableImageUpdate(workspace({ access: "use", base_image: update })),
    ).toBeNull();
    expect(
      availableImageUpdate(
        workspace({ base_image: update, pending_base_image: update }),
      ),
    ).toBeNull();
    expect(availableImageUpdate(workspace({ base_image: IMAGE }))).toBeNull();

    const rows = [
      workspace({ name: "used", access: "use" }),
      workspace({ name: "previewed", access: "previews" }),
    ];
    expect(
      workspacePickerActions(rows, null).map((action) => action.id),
    ).toEqual(["used"]);
  });
});

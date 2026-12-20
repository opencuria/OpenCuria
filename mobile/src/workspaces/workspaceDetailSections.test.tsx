import type { WorkspaceAccess } from "@opencuria/chat-core/workspaceAccess";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { WorkspaceSettingsForm } from "@opencuria/chat-core/workspaceCreation";
import { buildRunner } from "@opencuria/client/types/runners.fixtures";
import {
  enterRow,
  hasRow,
  pressRow,
  rowById,
  rowIds,
  rowOfKind,
} from "../ui/formRows.fixtures";
import {
  ACCESS_ROUTE,
  TEST_LOGINS_ROUTE,
  detailSections,
  type DetailContext,
} from "./workspaceDetailSections";
import { workspaceState } from "./workspacePresentation";
import { baseImage, workspace } from "./workspaces.fixtures";

const NOW = new Date("2026-11-03T10:00:00Z");

const form: WorkspaceSettingsForm = {
  name: "api",
  credentialIds: [],
  pluginIds: [],
  vcpus: 2,
  memoryMb: 4096,
  diskSizeGb: 50,
  desktopWidth: 1920,
  desktopHeight: 1080,
  sharing: "private",
};

function context(
  target: Workspace,
  overrides: Partial<DetailContext> = {},
): DetailContext {
  return {
    workspace: target,
    state: workspaceState(target),
    runner: buildRunner({ id: "runner-1", name: "Office runner" }),
    limits: {
      minVcpus: 1,
      maxVcpus: 8,
      defaultVcpus: 2,
      minMemoryMb: 1024,
      maxMemoryMb: 16384,
      defaultMemoryMb: 4096,
      minDiskSizeGb: 20,
      maxDiskSizeGb: 200,
      defaultDiskSizeGb: 50,
    },
    form,
    edit: jest.fn(),
    editable: true,
    canOpenChat: true,
    summary: { text: "GitHub · 1 credential", issue: null },
    onQuickAction: jest.fn(),
    onRemove: jest.fn(),
    ...overrides,
  };
}

const running = workspace({ id: "ws-api", name: "api", last_activity_at: "" });

function header(sheet: DetailContext) {
  return rowOfKind(detailSections(sheet), "workspace-header", "header");
}

beforeEach(() => {
  jest.useFakeTimers({ now: NOW });
});
afterEach(() => {
  jest.useRealTimers();
});

describe("detailSections", () => {
  it("lays out status, settings and removal", () => {
    const sections = detailSections(context(running));
    expect(sections.map((section) => section.id)).toEqual([
      "header",
      "status",
      "test-logins",
      "general",
      "sharing",
      "access",
      "resources",
      "danger",
    ]);
    expect(rowIds(sections)).toEqual([
      "workspace-header",
      "image",
      "runner",
      "test-logins-link",
      "name",
      "sharing-level",
      "access-link",
      "vcpus",
      "memory",
      "disk",
      "desktop",
      "remove",
    ]);
    expect(rowById(sections, "image")).toMatchObject({ value: "—" });
    expect(rowById(sections, "runner")).toMatchObject({
      value: "Office runner",
      tone: "muted",
    });
  });

  it("offers stop for a running workspace and start otherwise", () => {
    expect(header(context(running)).actions.map((a) => a.id)).toEqual([
      "open",
      "stop",
      "capture",
    ]);
    const stopped = workspace({ status: "stopped" });
    expect(header(context(stopped)).actions.map((a) => a.id)).toEqual([
      "open",
      "start",
      "capture",
    ]);
    const offline = workspace({ runner_online: false });
    expect(header(context(offline)).actions[1]).toMatchObject({ id: "start" });
    expect(
      header(context(running, { canOpenChat: false })).actions[0],
    ).toMatchObject({ id: "open", disabled: true });
    const sheet = context(running);
    header(sheet).onAction("capture");
    expect(sheet.onQuickAction).toHaveBeenCalledWith("capture");
  });

  it("offers reset or update when the image allows it", () => {
    const updatable = workspace({ base_image: baseImage });
    expect(header(context(updatable)).actions.at(-1)).toMatchObject({
      id: "reset",
      title: "Update",
    });
    const current = workspace({
      base_image: { ...baseImage, update_available: false, latest_id: null },
    });
    expect(header(context(current)).actions.at(-1)).toMatchObject({
      id: "reset",
      title: "Reset",
    });
    const offline = workspace({ base_image: baseImage, runner_online: false });
    expect(
      header(context(offline)).actions.some((action) => action.id === "reset"),
    ).toBe(false);
  });

  it("names the image, an available update and an offline runner", () => {
    const sections = detailSections(
      context(
        workspace({
          base_image: baseImage,
          runner_online: false,
          last_activity_at: NOW.toISOString(),
        }),
        { runner: undefined },
      ),
    );
    expect(rowById(sections, "image")).toMatchObject({
      value: expect.stringContaining("node-dev") as unknown,
    });
    expect(rowById(sections, "update")).toMatchObject({
      value: "v4 available",
      tone: "accent",
    });
    expect(rowById(sections, "runner")).toMatchObject({
      value: "Runner · offline",
      tone: "warning",
    });
    expect(rowById(sections, "activity")).toMatchObject({ value: "Just now" });
    const pending = detailSections(
      context(
        workspace({ base_image: baseImage, pending_base_image: baseImage }),
      ),
    );
    expect(hasRow(pending, "update")).toBe(false);
  });

  it("explains why a workspace needs attention", () => {
    const problem = (target: Workspace) =>
      detailSections(context(target))
        .flatMap((section) => section.rows)
        .filter((row) => row.id === "problem");
    expect(problem(workspace({ intervention_required: true }))).toEqual([
      expect.objectContaining({
        text: "Checking an interrupted operation. Actions unlock after recovery.",
      }),
    ]);
    expect(
      problem(workspace({ intervention_required: true, runner_online: false })),
    ).toEqual([
      expect.objectContaining({
        text: "Runner offline. Recovery continues when it reconnects.",
      }),
    ]);
    expect(
      problem(
        workspace({ status: "delete_failed", delete_last_error: "Disk busy" }),
      ),
    ).toEqual([expect.objectContaining({ text: "Disk busy", tone: "danger" })]);
    expect(
      problem(workspace({ status: "failed", lifecycle_diagnostic: "No KVM" })),
    ).toEqual([expect.objectContaining({ text: "No KVM" })]);
    expect(problem(workspace({ status: "failed" }))).toEqual([]);
  });

  it("edits the name, resources and desktop size while editable", () => {
    const sheet = context(running);
    const sections = detailSections(sheet);
    enterRow(sections, "name", "api-v2");
    rowOfKind(sections, "vcpus", "stepper").onChange(4);
    enterRow(sections, "desktop", "2560x1440");
    expect(jest.mocked(sheet.edit).mock.calls).toEqual([
      [{ name: "api-v2" }],
      [{ ...form, vcpus: 4 }],
      [{ desktopWidth: 2560, desktopHeight: 1440 }],
    ]);
    expect(sections.find((s) => s.id === "general")?.footer).toBeUndefined();

    const locked = detailSections(context(running, { editable: false }));
    for (const id of ["name", "vcpus", "memory", "disk", "desktop"])
      expect(rowById(locked, id)).toMatchObject({ disabled: true });
    expect(locked.find((s) => s.id === "general")?.footer).toMatch(
      /^Settings can be changed while the workspace is running or stopped/,
    );
  });

  it("links to plugins and credentials with the selection or its issue", () => {
    const link = (summary: DetailContext["summary"]) =>
      rowById(detailSections(context(running, { summary })), "access-link");
    expect(link({ text: "GitHub", issue: null })).toMatchObject({
      subtitle: "GitHub",
      subtitleTone: "muted",
      busy: false,
      route: ACCESS_ROUTE,
    });
    expect(
      link({ text: "GitHub", issue: "Choose a credential" }),
    ).toMatchObject({
      subtitle: "Choose a credential",
      subtitleTone: "warning",
    });
    expect(link(null)).toMatchObject({ subtitle: "Loading…", busy: true });
  });

  it("links to the test logins of the workspace's apps", () => {
    expect(
      rowOfKind(detailSections(context(running)), "test-logins-link", "link"),
    ).toMatchObject({ title: "Test logins", route: TEST_LOGINS_ROUTE });
  });

  it("removes, or retries a failed removal", () => {
    const sheet = context(running);
    pressRow(detailSections(sheet), "remove");
    expect(sheet.onRemove).toHaveBeenCalledTimes(1);
    expect(
      rowById(
        detailSections(context(workspace({ status: "delete_failed" }))),
        "remove",
      ),
    ).toMatchObject({ title: "Retry removal" });
  });

  it("shows when an idle workspace stops on its own", () => {
    const stopping = workspace({
      auto_stop_at: new Date(NOW.getTime() + 5 * 60_000).toISOString(),
    });
    expect(header(context(stopping)).subtitle).toMatch(/ · Stops in 5 min$/);
  });

  it("lets the owner share the workspace and names what members reach", () => {
    const footer = (sharing: WorkspaceSettingsForm["sharing"]) =>
      detailSections(context(running, { form: { ...form, sharing } })).find(
        (section) => section.id === "sharing",
      )?.footer;
    expect(footer("private")).toBe("Only you can see it.");
    expect(footer("previews")).toBe("Members can open its web previews.");
    expect(footer("use")).toBe(
      "Members can also use its chats, Git, desktop, terminal and files. They work with its credentials and plugins.",
    );
    expect(footer("manage")).toMatch(/ They work with its credentials/);

    const sheet = context(running);
    const picker = rowOfKind(detailSections(sheet), "sharing-level", "picker");
    expect(picker).toMatchObject({ label: "Sharing", value: "private" });
    expect(picker.groups[0]?.options.map((option) => option.label)).toEqual([
      "Private",
      "Previews",
      "Chats and tools",
      "Full access",
    ]);
    picker.onChange("unknown");
    picker.onChange("use");
    expect(jest.mocked(sheet.edit).mock.calls).toEqual([[{ sharing: "use" }]]);
    expect(
      rowById(
        detailSections(context(running, { editable: false })),
        "sharing-level",
      ),
    ).toMatchObject({ disabled: true });
  });

  it.each<[WorkspaceAccess, string[], string[]]>([
    [
      "owner",
      [
        "header",
        "status",
        "test-logins",
        "general",
        "sharing",
        "access",
        "resources",
        "danger",
      ],
      ["open", "stop", "capture", "reset"],
    ],
    [
      "manage",
      ["header", "status", "test-logins", "general", "resources", "danger"],
      ["open", "stop", "reset"],
    ],
    ["use", ["header", "status", "test-logins"], ["open"]],
    ["previews", ["header", "status"], []],
  ])(
    "shows %s access only the sections and actions it allows",
    (access, sectionIds, actionIds) => {
      const shared = workspace({
        access,
        base_image: { ...baseImage, update_available: false },
      });
      const sections = detailSections(context(shared));
      expect(sections.map((section) => section.id)).toEqual(sectionIds);
      expect(header(context(shared)).actions.map((a) => a.id)).toEqual(
        actionIds,
      );
    },
  );

  it("names who shares a workspace and leaves its updates to managers", () => {
    const update = (access: WorkspaceAccess) =>
      detailSections(
        context(workspace({ access, base_image: baseImage })),
      ).flatMap((section) => section.rows.map((row) => row.id));
    expect(update("manage")).toContain("update");
    expect(update("use")).not.toContain("update");
    expect(header(context(workspace({ access: "use" }))).subtitle).toBe(
      "Running · Shared by Ada Lovelace",
    );
    expect(header(context(running)).subtitle).toBe("Running");
  });

  it("points a member with previews only to the web app", () => {
    const status = (access: WorkspaceAccess) =>
      detailSections(context(workspace({ access }))).find(
        (section) => section.id === "status",
      )?.footer;
    expect(status("previews")).toBe("Open its web previews in the web app.");
    expect(status("use")).toBeUndefined();
  });
});

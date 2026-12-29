import {
  buildImageDefinition,
  buildImageInstance,
  buildListedRunnerBuild,
} from "@opencuria/client/types/images.fixtures";
import { buildRunner } from "@opencuria/client/types/runners.fixtures";
import { getDefinitionActions } from "@opencuria/chat-core/imageDefinitionLifecycle";
import {
  hasRow,
  pressRow,
  rowIds,
  rowOfKind,
} from "../../../ui/formRows.fixtures";
import {
  buildSection,
  definitionMenu,
  deleteSections,
  recipeSection,
  runnerLabel,
  type BuildView,
} from "./definitionSections";

const definition = buildImageDefinition({
  id: "d1",
  name: "Python",
  base_distro: "ubuntu:22.04",
  packages: ["python3", "git"],
});
const online = buildRunner({
  id: "runner-abcdef123",
  name: "Office",
  status: "online",
});

function view(overrides: Partial<BuildView> = {}): BuildView {
  return {
    definition,
    locked: false,
    isAdmin: true,
    isInstanceAdmin: false,
    busy: null,
    act: jest.fn(),
    push: jest.fn(),
    ...overrides,
  };
}

describe("definitionMenu", () => {
  it("offers admins the allowed actions and members none", () => {
    const actions = getDefinitionActions({
      is_standard: false,
      status: "deactivated",
    });
    expect(definitionMenu(actions, true).map((action) => action.id)).toEqual([
      "duplicate",
      "edit",
      "enable",
    ]);
    expect(definitionMenu(actions, false)).toEqual([]);
    expect(
      definitionMenu(
        getDefinitionActions({ is_standard: true, status: "active" }),
        true,
      ).map((action) => action.id),
    ).toEqual(["duplicate"]);
  });
});

describe("recipeSection", () => {
  it("shows status, base distro and packages with the description below", () => {
    const section = recipeSection({
      ...definition,
      description: "Data science",
    });
    expect(rowOfKind(section.rows, "base", "value").value).toBe("ubuntu:22.04");
    expect(rowOfKind(section.rows, "packages", "value").value).toBe(
      "python3, git",
    );
    expect(section).toMatchObject({
      footer: "Data science",
      footerTone: "muted",
    });
  });

  it("shows a failed deletion's reason and an empty recipe", () => {
    const section = recipeSection({
      ...definition,
      base_distro: "",
      packages: [],
      status: "delete_failed",
      delete_last_error: "Runner offline",
    });
    expect(rowOfKind(section.rows, "summary", "value")).toMatchObject({
      value: "Delete failed",
      tone: "danger",
    });
    expect(rowOfKind(section.rows, "base", "value").value).toBe("—");
    expect(rowOfKind(section.rows, "packages", "value").value).toBe("None");
    expect(section).toMatchObject({
      footer: "Runner offline",
      footerTone: "danger",
    });
  });
});

describe("runnerLabel", () => {
  it("names a runner, or shows the start of its id", () => {
    expect(runnerLabel(online)).toBe("Office");
    expect(runnerLabel({ ...online, name: "" })).toBe("runner-a");
  });
});

describe("buildSection", () => {
  const versions = [
    buildImageInstance({ id: "g2", version: 2, is_latest: true }),
    buildImageInstance({
      id: "g1",
      version: 1,
      is_latest: false,
      status: "ready",
    }),
  ];
  const active = buildListedRunnerBuild({
    status: "active",
    current_generation_id: "g2",
    versions,
  });

  it("shows an active build's latest version, actions and versions to admins", () => {
    const actions = view();
    const section = buildSection(online, active, actions);
    expect(section.title).toBe("Office");
    expect(rowIds(section.rows)).toEqual([
      "status-runner-abcdef123",
      "latest-runner-abcdef123",
      "runner-abcdef123-rebuild",
      "runner-abcdef123-deactivate",
      "runner-abcdef123-remove",
      "version-g2",
      "version-g1",
    ]);
    expect(
      rowOfKind(section.rows, "latest-runner-abcdef123", "value").value,
    ).toBe("v2");
    expect(
      rowOfKind(section.rows, "runner-abcdef123-remove", "button"),
    ).toMatchObject({
      destructive: true,
      symbol: "trash",
    });
    pressRow(section.rows, "runner-abcdef123-deactivate");
    expect(actions.act).toHaveBeenCalledWith(online, active, "deactivate");
    expect(rowOfKind(section.rows, "version-g1", "item").actions).toHaveLength(
      1,
    );
  });

  it("shows members only the build log and no version deletion", () => {
    const failed = buildListedRunnerBuild({ status: "failed", versions });
    const section = buildSection(online, failed, view({ isAdmin: false }));
    expect(rowIds(section.rows)).toEqual([
      "status-runner-abcdef123",
      "runner-abcdef123-view_log",
      "version-g2",
      "version-g1",
    ]);
    expect(
      rowOfKind(section.rows, "version-g1", "item").actions,
    ).toBeUndefined();
  });

  it("leaves a global recipe's build on an instance runner to instance admins", () => {
    const instance = { ...online, organization_id: null };
    const readOnly = buildSection(instance, active, view());
    expect(rowIds(readOnly.rows)).toEqual([
      "status-runner-abcdef123",
      "latest-runner-abcdef123",
      "version-g2",
      "version-g1",
    ]);
    expect(
      rowOfKind(readOnly.rows, "version-g1", "item").actions,
    ).toBeUndefined();
    const managed = buildSection(
      instance,
      active,
      view({ isAdmin: false, isInstanceAdmin: true }),
    );
    expect(rowIds(managed.rows)).toContain("runner-abcdef123-rebuild");
    // The organization's own recipes stay its admins' on instance runners.
    const recipe = view({
      definition: { ...definition, organization_id: "org-1" },
    });
    expect(rowIds(buildSection(instance, active, recipe).rows)).toContain(
      "runner-abcdef123-rebuild",
    );
  });

  it("marks the running action busy and disables the others", () => {
    const section = buildSection(
      online,
      active,
      view({ busy: "runner-abcdef123:rebuild" }),
    );
    expect(
      rowOfKind(section.rows, "runner-abcdef123-rebuild", "button"),
    ).toMatchObject({
      busy: true,
      disabled: true,
    });
    expect(
      rowOfKind(section.rows, "runner-abcdef123-remove", "button"),
    ).toMatchObject({
      busy: false,
      disabled: true,
    });
  });

  it("offers building on a runner without a build and nothing while locked", () => {
    const offline = { ...online, status: "offline" as const };
    const none = buildSection(offline, undefined, view());
    expect(none.title).toBe("Office · Offline");
    expect(rowIds(none.rows)).toEqual([
      "status-runner-abcdef123",
      "runner-abcdef123-build",
    ]);
    const locked = buildSection(online, active, view({ locked: true }));
    expect(hasRow(locked.rows, "runner-abcdef123-rebuild")).toBe(false);
    expect(
      rowOfKind(locked.rows, "version-g1", "item").actions,
    ).toBeUndefined();
  });
});

describe("deleteSections", () => {
  it("lets admins delete the definition or retry a failed deletion", () => {
    const push = jest.fn();
    const sections = deleteSections(
      definition,
      getDefinitionActions({ is_standard: false, status: "active" }),
      { isAdmin: true, busy: null, push },
    );
    expect(rowOfKind(sections, "delete", "button").title).toBe(
      "Delete definition",
    );
    pressRow(sections, "delete");
    expect(push).toHaveBeenCalledWith("deletion:definition:d1:Python");
    const retry = deleteSections(
      definition,
      getDefinitionActions({ is_standard: false, status: "delete_failed" }),
      { isAdmin: true, busy: "x", push },
    );
    expect(rowOfKind(retry, "delete", "button")).toMatchObject({
      title: "Retry delete",
      disabled: true,
    });
  });

  it("offers nothing to members or for a standard definition", () => {
    const actions = getDefinitionActions({
      is_standard: false,
      status: "active",
    });
    expect(
      deleteSections(definition, actions, {
        isAdmin: false,
        busy: null,
        push: jest.fn(),
      }),
    ).toEqual([]);
    expect(
      deleteSections(
        definition,
        getDefinitionActions({ is_standard: true, status: "active" }),
        { isAdmin: true, busy: null, push: jest.fn() },
      ),
    ).toEqual([]);
  });
});

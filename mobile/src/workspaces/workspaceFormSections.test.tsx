import type { Plugin } from "@opencuria/chat-core/plugins";
import type { QemuResourceLimits } from "@opencuria/chat-core/workspaceCreation";
import { buildCredential } from "@opencuria/client/types/credentials.fixtures";
import { plugin as buildPlugin } from "../settings/pages/access/plugins.fixtures";
import {
  enterRow,
  hasRow,
  pressRow,
  rowById,
  rowIds,
  rowOfKind,
  toggleRow,
} from "../ui/formRows.fixtures";
import type { WorkspaceCatalog } from "./useWorkspaceCatalog";
import { workspaceCatalog } from "./workspaces.fixtures";
import {
  desktopSizeRow,
  pluginCredentialSections,
  resourceRows,
  resourcesValid,
} from "./workspaceFormSections";

type Requirement = Plugin["credential_requirements"][number];

const requirement = (overrides: Partial<Requirement> = {}): Requirement => ({
  id: "req-gh",
  key: "GITHUB_TOKEN",
  description: "",
  required: true,
  service_id: "svc-gh",
  service_name: "GitHub",
  service_slug: "github",
  credential_type: "env",
  credential_id: null,
  credential_name: "",
  credential_scope: "",
  ...overrides,
});

const github = buildPlugin({
  id: "plugin-gh",
  name: "GitHub",
  description: "Issues and pull requests",
  available: true,
  organization_id: null,
  credential_requirements: [
    requirement(),
    // The plugin brings this one itself.
    requirement({ id: "req-own", service_id: "svc-own", credential_id: "c" }),
  ],
});
const notes = buildPlugin({
  id: "plugin-notes",
  name: "Notes",
  description: "",
  available: true,
  organization_id: "org",
  credential_requirements: [
    requirement({
      id: "req-db",
      required: false,
      service_id: "svc-db",
      service_name: "Database",
    }),
  ],
});
const otherOrg = buildPlugin({
  id: "plugin-other",
  available: true,
  organization_id: "org-other",
});

const personal = buildCredential({
  id: "cred-personal",
  name: "Personal GitHub",
  service_id: "svc-gh",
  service_name: "GitHub",
});
const shared = buildCredential({
  id: "cred-shared",
  name: "Team GitHub",
  scope: "organization",
  service_id: "svc-gh",
  service_name: "GitHub",
});
const oauth = buildCredential({
  id: "cred-oauth",
  name: "Linear",
  service_id: "svc-linear",
  service_name: "Linear",
  credential_type: "mcp_oauth",
  oauth_connected: false,
});

function catalog(overrides: Partial<WorkspaceCatalog> = {}) {
  return workspaceCatalog({
    plugins: [github, notes, otherOrg],
    credentials: [personal],
    ...overrides,
  });
}

function selection(
  pluginIds: string[],
  credentialIds: string[],
  overrides: Partial<WorkspaceCatalog> = {},
) {
  const onPluginIds = jest.fn<undefined, [string[]]>();
  const onCredentialIds = jest.fn<undefined, [string[]]>();
  const built = pluginCredentialSections({
    catalog: catalog(overrides),
    organizationId: "org",
    pluginIds,
    credentialIds,
    onPluginIds,
    onCredentialIds,
  });
  return { ...built, onPluginIds, onCredentialIds };
}

describe("pluginCredentialSections", () => {
  it("says the catalog is loading or failed, and retries", () => {
    const loading = selection([], [], { ready: false });
    expect(loading).toMatchObject({ valid: false, summary: null });
    expect(rowIds(loading.sections)).toEqual(["catalog-loading"]);

    const reload = jest.fn(() => Promise.resolve());
    const failed = selection([], [], { error: "Server down", reload });
    expect(failed).toMatchObject({
      valid: false,
      summary: { text: "Couldn’t load", issue: "Server down" },
    });
    expect(rowIds(failed.sections)).toEqual(["catalog-error", "catalog-retry"]);
    pressRow(failed.sections, "catalog-retry");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("offers only plugins of this organization or for everyone", () => {
    const { sections } = selection([], []);
    expect(rowIds(sections)).toEqual([
      "plugin-plugin-gh",
      "plugin-plugin-notes",
      "credential-cred-personal",
    ]);
    expect(rowById(sections, "plugin-plugin-gh")).toMatchObject({
      subtitle: "Issues and pull requests",
      value: false,
    });
    expect(rowById(sections, "plugin-plugin-notes")).toMatchObject({
      subtitle: undefined,
    });
  });

  it("attaches the only matching credential when a plugin is turned on", () => {
    const one = selection([], []);
    toggleRow(one.sections, "plugin-plugin-gh", true);
    expect(one.onPluginIds).toHaveBeenCalledWith(["plugin-gh"]);
    expect(one.onCredentialIds).toHaveBeenCalledWith(["cred-personal"]);

    const two = selection([], [], { credentials: [personal, shared] });
    toggleRow(two.sections, "plugin-plugin-gh", true);
    expect(two.onCredentialIds).not.toHaveBeenCalled();

    const off = selection(["plugin-gh", "plugin-notes"], ["cred-personal"]);
    toggleRow(off.sections, "plugin-plugin-gh", false);
    expect(off.onPluginIds).toHaveBeenCalledWith(["plugin-notes"]);
    expect(off.onCredentialIds).not.toHaveBeenCalled();
  });

  it("asks for the credentials an enabled plugin needs", () => {
    const choose = selection(["plugin-gh"], [], {
      credentials: [personal, shared],
    });
    expect(choose.valid).toBe(false);
    expect(rowById(choose.sections, "plugin-plugin-gh")).toMatchObject({
      subtitle: "Choose a credential for GitHub",
      subtitleTone: "warning",
    });
    const picker = rowOfKind(
      choose.sections,
      "requirement-plugin-gh-req-gh",
      "picker",
    );
    expect(picker.value).toBe("");
    expect(picker.groups[0]?.options).toEqual([
      { value: "", label: "Choose", disabled: true },
      { value: "cred-personal", label: "Personal GitHub" },
      { value: "cred-shared", label: "Team GitHub" },
    ]);
    // The credential the plugin brings itself gets no row.
    expect(hasRow(choose.sections, "requirement-plugin-gh-req-own")).toBe(
      false,
    );
    expect(choose.sections[0]).toMatchObject({
      footer: "Choose the credentials the selected plugins need before saving.",
      footerTone: "warning",
    });

    const missing = selection(["plugin-gh"], [], { credentials: [] });
    expect(rowById(missing.sections, "plugin-plugin-gh")).toMatchObject({
      subtitle: "Add a credential for GitHub in Settings → Credentials",
    });
    expect(
      rowById(missing.sections, "requirement-plugin-gh-req-gh"),
    ).toMatchObject({
      kind: "note",
      text: "Add a credential for GitHub in Settings → Credentials",
    });
    expect(rowById(missing.sections, "credentials-empty")).toMatchObject({
      text: "No credentials yet. Add them in Settings → Credentials.",
    });
  });

  it("names a disconnected credential to reconnect", () => {
    const disconnected = { ...oauth, service_id: "svc-gh" };
    const { sections } = selection(["plugin-gh"], [], {
      credentials: [disconnected],
    });
    expect(rowById(sections, "requirement-plugin-gh-req-gh")).toMatchObject({
      text: "Reconnect Linear in the web app",
    });
  });

  it("swaps the credential of a service through its picker", () => {
    const chosen = selection(["plugin-gh"], ["cred-personal", "cred-other"], {
      credentials: [personal, shared],
    });
    expect(rowById(chosen.sections, "plugin-plugin-gh")).toMatchObject({
      subtitle: "Uses GitHub",
    });
    enterRow(chosen.sections, "requirement-plugin-gh-req-gh", "cred-shared");
    expect(chosen.onCredentialIds).toHaveBeenLastCalledWith([
      "cred-other",
      "cred-shared",
    ]);
  });

  it("lets an optional credential stay unset", () => {
    const db = buildCredential({ id: "cred-db", service_id: "svc-db" });
    const optional = selection(["plugin-notes"], ["cred-db"], {
      credentials: [db],
    });
    expect(optional.valid).toBe(true);
    const picker = rowOfKind(
      optional.sections,
      "requirement-plugin-notes-req-db",
      "picker",
    );
    expect(picker).toMatchObject({
      label: "Database (optional)",
      value: "cred-db",
    });
    expect(picker.groups[0]?.options[0]).toEqual({
      value: "__none__",
      label: "None",
    });
    enterRow(optional.sections, "requirement-plugin-notes-req-db", "__none__");
    expect(optional.onCredentialIds).toHaveBeenLastCalledWith([]);
    const unset = selection(["plugin-notes"], [], { credentials: [db] });
    expect(
      rowById(unset.sections, "requirement-plugin-notes-req-db"),
    ).toMatchObject({ value: "__none__" });
    const without = selection(["plugin-notes"], [], { credentials: [] });
    expect(hasRow(without.sections, "requirement-plugin-notes-req-db")).toBe(
      false,
    );
  });

  it("describes credentials and keeps one per service", () => {
    const { sections, onCredentialIds } = selection(
      ["plugin-gh"],
      ["cred-personal"],
      { credentials: [personal, shared, oauth] },
    );
    expect(rowById(sections, "credential-cred-personal")).toMatchObject({
      subtitle: "GitHub · Personal · Used by GitHub",
      subtitleTone: "muted",
      value: true,
      disabled: false,
    });
    expect(rowById(sections, "credential-cred-shared")).toMatchObject({
      subtitle: "GitHub · Organization",
      value: false,
    });
    expect(rowById(sections, "credential-cred-oauth")).toMatchObject({
      subtitle: "Linear · Personal · Reconnect in the web app",
      subtitleTone: "warning",
      disabled: true,
    });
    toggleRow(sections, "credential-cred-shared", true);
    expect(onCredentialIds).toHaveBeenLastCalledWith(["cred-shared"]);

    const duplicate = selection([], ["cred-personal", "cred-shared"], {
      credentials: [personal, shared],
    });
    expect(duplicate.valid).toBe(false);
    expect(duplicate.sections.at(-1)).toMatchObject({
      footer: "Choose only one credential per service.",
      footerTone: "danger",
    });
    expect(selection([], []).sections.at(-1)).toMatchObject({
      footer:
        "One credential per service; several website logins. Secrets stay on the server.",
      footerTone: "muted",
    });
  });

  it("lets several website logins be selected at once", () => {
    const login = (id: string) =>
      buildCredential({
        id,
        name: id,
        service_id: "svc-login",
        service_name: "Website Login",
        credential_type: "website_login",
      });
    const both = selection([], ["login-github"], {
      credentials: [login("login-github"), login("login-gitlab")],
    });
    toggleRow(both.sections, "credential-login-gitlab", true);
    expect(both.onCredentialIds).toHaveBeenLastCalledWith([
      "login-github",
      "login-gitlab",
    ]);
    const selected = selection([], ["login-github", "login-gitlab"], {
      credentials: [login("login-github"), login("login-gitlab")],
    });
    expect(selected.valid).toBe(true);
  });

  it("lists selections the catalog no longer has, to turn them off", () => {
    const stale = selection(["plugin-gone-1234"], ["cred-gone-5678"]);
    expect(stale.valid).toBe(false);
    expect(rowById(stale.sections, "plugin-plugin-gone-1234")).toMatchObject({
      label: "Unavailable plugin (plugin-g)",
      subtitle: "Turn off to save",
    });
    toggleRow(stale.sections, "plugin-plugin-gone-1234", false);
    expect(stale.onPluginIds).toHaveBeenCalledWith([]);
    toggleRow(stale.sections, "credential-cred-gone-5678", false);
    expect(stale.onCredentialIds).toHaveBeenCalledWith([]);
  });

  it("summarizes a valid selection", () => {
    expect(selection(["plugin-gh"], ["cred-personal"])).toMatchObject({
      valid: true,
      summary: { text: "GitHub · 1 credential", issue: null },
    });
  });
});

const limits: QemuResourceLimits = {
  minVcpus: 1,
  maxVcpus: 8,
  defaultVcpus: 2,
  minMemoryMb: 1024,
  maxMemoryMb: 16384,
  defaultMemoryMb: 4096,
  minDiskSizeGb: 20,
  maxDiskSizeGb: 200,
  defaultDiskSizeGb: 50,
};

describe("resourceRows and resourcesValid", () => {
  const resources = { vcpus: 2, memoryMb: 2048, diskSizeGb: 120 };

  it("steps within the runner's limits and reports each change", () => {
    const onChange = jest.fn();
    const rows = resourceRows({ resources, limits, onChange });
    expect(rowById(rows, "vcpus")).toMatchObject({ min: 1, max: 8, step: 1 });
    expect(rowById(rows, "memory")).toMatchObject({
      min: 1024,
      max: 16384,
      step: 512,
    });
    expect(rowById(rows, "disk")).toMatchObject({
      min: 20,
      max: 200,
      step: 10,
    });
    rowOfKind(rows, "vcpus", "stepper").onChange(4);
    rowOfKind(rows, "memory", "stepper").onChange(2560);
    rowOfKind(rows, "disk", "stepper").onChange(130);
    expect(onChange.mock.calls).toEqual([
      [{ ...resources, vcpus: 4 }],
      [{ ...resources, memoryMb: 2560 }],
      [{ ...resources, diskSizeGb: 130 }],
    ]);
    expect(
      rowOfKind(
        resourceRows({
          resources: { vcpus: 1, memoryMb: 8192, diskSizeGb: 40 },
          limits,
          onChange,
        }),
        "memory",
        "stepper",
      ).step,
    ).toBe(1024);
  });

  it("validates the resources against the limits", () => {
    expect(resourcesValid(resources, limits)).toBe(true);
    expect(resourcesValid({ ...resources, vcpus: 9 }, limits)).toBe(false);
    expect(resourcesValid({ ...resources, diskSizeGb: 10 }, limits)).toBe(
      false,
    );
  });
});

describe("desktopSizeRow", () => {
  it("offers the common sizes and keeps a custom one selectable", () => {
    const onChange = jest.fn();
    const common = rowOfKind(
      [desktopSizeRow({ width: 1920, height: 1080, onChange })],
      "desktop",
      "picker",
    );
    expect(common.value).toBe("1920x1080");
    expect(common.groups[0]?.options).toHaveLength(5);
    const custom = rowOfKind(
      [desktopSizeRow({ width: 1000, height: 700, onChange })],
      "desktop",
      "picker",
    );
    expect(custom.groups[0]?.options.at(-1)).toEqual({
      value: "1000x700",
      label: "1000 × 700",
    });
    custom.onChange("2560x1440");
    custom.onChange("broken");
    expect(onChange.mock.calls).toEqual([[2560, 1440]]);
  });
});

import { describe, expect, it } from "vitest";
import { getWorkspaceActionAvailability } from "../src/workspaceLifecycle";
import {
  autoAttachCredentials,
  evaluateWorkspacePluginSelection,
} from "../src/workspaceConfiguration";
import { sharedWorkspaceLabel } from "../src/imageVersions";
import {
  compatibleRunners,
  definitionImageInstanceForRunner,
  fitQemuResources,
  isDesktopSizeValid,
  isWorkspaceSettingsChanged,
  qemuResourceLimits,
  workspaceImageOptions,
  workspaceSettingsForm,
  workspaceUpdatePayload,
} from "../src/workspaceCreation";
import { itemAt } from "../src/lists";

const workspace = {
  status: "running",
  runner_online: true,
  active_operation: null,
  intervention_required: false,
  has_active_session: false,
};

const runner = (id: string, status = "online") => ({
  id,
  name: id,
  status,
  qemu_min_vcpus: 1,
  qemu_max_vcpus: 16,
  qemu_default_vcpus: 4,
  qemu_min_memory_mb: 2048,
  qemu_max_memory_mb: 32768,
  qemu_default_memory_mb: 8192,
  qemu_min_disk_size_gb: 20,
  qemu_max_disk_size_gb: 500,
  qemu_default_disk_size_gb: 80,
});

describe("workspace lifecycle", () => {
  it("only offers actions the workspace can take", () => {
    expect(getWorkspaceActionAvailability(workspace)).toMatchObject({
      start: false,
      stop: true,
      edit: true,
      reset: false,
      remove: true,
    });
    expect(
      getWorkspaceActionAvailability({
        ...workspace,
        status: "stopped",
        runner_online: false,
      }),
    ).toMatchObject({ start: false, edit: false, remove: true });
    expect(
      getWorkspaceActionAvailability({
        ...workspace,
        active_operation: "starting",
      }),
    ).toMatchObject({ stop: false, edit: false, remove: false });
  });
});

describe("workspace plugin and credential selection", () => {
  const plugin = {
    id: "plugin-1",
    available: true,
    organization_id: null,
    credential_requirements: [
      { id: "req", key: "GITHUB_TOKEN", required: true, service_id: "github" },
    ],
  };
  const token = {
    id: "token",
    service_id: "github",
    credential_type: "env",
    oauth_connected: false,
  };

  it("blocks saving until required credentials are selected", () => {
    const missing = evaluateWorkspacePluginSelection({
      plugins: [plugin],
      credentials: [token],
      organizationId: "org",
      pluginIds: ["plugin-1"],
      credentialIds: [],
    });
    expect(missing.valid).toBe(false);
    expect(missing.missingRequired).toHaveLength(1);
    const ready = evaluateWorkspacePluginSelection({
      plugins: [plugin],
      credentials: [token],
      organizationId: "org",
      pluginIds: ["plugin-1"],
      credentialIds: ["token"],
    });
    expect(ready.valid).toBe(true);
  });

  it("flags unavailable plugins, removed credentials and duplicate services", () => {
    const result = evaluateWorkspacePluginSelection({
      plugins: [{ ...plugin, organization_id: "other-org" }],
      credentials: [token, { ...token, id: "token-2" }],
      organizationId: "org",
      pluginIds: ["plugin-1"],
      credentialIds: ["token", "token-2", "gone"],
    });
    expect(result.catalog).toHaveLength(0);
    expect(result.unavailablePluginIds).toEqual(["plugin-1"]);
    expect(result.unavailableCredentialIds).toEqual(["gone"]);
    expect(result.duplicateServiceIds).toEqual(["github"]);
    expect(result.valid).toBe(false);
  });

  it("attaches the only matching credential when a plugin is enabled", () => {
    const oauth = {
      id: "oauth",
      service_id: "linear",
      credential_type: "mcp_oauth",
      oauth_connected: false,
    };
    const withOAuth = {
      ...plugin,
      credential_requirements: [
        ...plugin.credential_requirements,
        { id: "req-2", key: "linear", required: true, service_id: "linear" },
      ],
    };
    // Disconnected OAuth credentials are left for the user to reconnect.
    expect(autoAttachCredentials(withOAuth, [], [token, oauth])).toEqual([
      "token",
    ]);
    // Two candidates: the user chooses.
    const ids: string[] = [];
    expect(
      autoAttachCredentials(plugin, ids, [token, { ...token, id: "token-2" }]),
    ).toBe(ids);
    // An existing selection of the service stays.
    expect(
      autoAttachCredentials(
        plugin,
        ["token-2"],
        [token, { ...token, id: "token-2" }],
      ),
    ).toEqual(["token-2"]);
    // A credential the plugin brings itself needs nothing.
    const own = {
      credential_requirements: [
        {
          ...itemAt(plugin.credential_requirements, 0),
          credential_id: "plugin-token",
        },
      ],
    };
    expect(autoAttachCredentials(own, [], [token])).toEqual([]);
  });
});

describe("workspace images and resources", () => {
  const options = workspaceImageOptions({
    definitions: [
      { id: "def", name: "Ubuntu", is_active: true, status: "active" },
      { id: "old", name: "Old", is_active: true, status: "pending_deletion" },
    ],
    buildsByDefinition: {
      def: [
        { runner_id: "r1", status: "active", image_instance_id: "art-1" },
        { runner_id: "r2", status: "active", image_instance_id: "art-2" },
        { runner_id: "r3", status: "active", image_instance_id: "art-3" },
      ],
      old: [{ runner_id: "r1", status: "active", image_instance_id: "art-x" }],
    },
    capturedImages: [
      {
        id: "cap",
        name: "node-dev",
        status: "active",
        runner_online: true,
        latest_id: "v2",
        latest_version: 2,
        versions: [{ id: "v2", status: "ready", source_runner_id: "r2" }],
      },
    ],
    runners: [runner("r1"), runner("r2"), runner("r3", "offline")],
  });

  it("places workspaces only on compatible online runners", () => {
    const definition = itemAt(options.definitions, 0);
    expect(
      compatibleRunners(definition, [runner("r1"), runner("r2")]).map(
        (entry) => entry.id,
      ),
    ).toEqual(["r1", "r2"]);
    expect(definitionImageInstanceForRunner(definition, "r2")).toBe("art-2");
    expect(definitionImageInstanceForRunner(definition, "")).toBe("art-1");
    expect(
      compatibleRunners(options.captured[0], [runner("r1"), runner("r2")]).map(
        (entry) => entry.id,
      ),
    ).toEqual(["r2"]);
  });

  it("raises defaults and minimums to the image minimums within runner maximums", () => {
    const windowsOptions = workspaceImageOptions({
      definitions: [
        {
          id: "win",
          name: "Windows 11",
          is_active: true,
          status: "active",
          guest_os: "windows",
          minimums: { vcpus: 2, memory_mb: 4096, disk_size_gb: 64 },
        },
      ],
      buildsByDefinition: {
        win: [{ runner_id: "r1", status: "active", image_instance_id: "a" }],
      },
      capturedImages: [],
      runners: [runner("r1")],
    });
    const windows = itemAt(windowsOptions.definitions, 0);
    expect(windows.guestOs).toBe("windows");
    expect(itemAt(options.definitions, 0)).toMatchObject({
      guestOs: "linux",
      minimums: null,
    });

    const small = { ...runner("r1"), qemu_default_vcpus: 1 };
    const limits = qemuResourceLimits(small, undefined, windows.minimums);
    expect(limits).toMatchObject({
      minVcpus: 2,
      defaultVcpus: 2,
      minMemoryMb: 4096,
      defaultMemoryMb: 8192,
      minDiskSizeGb: 64,
      defaultDiskSizeGb: 80,
      maxDiskSizeGb: 500,
    });
    // Switching from a Linux image follows the raised defaults.
    expect(
      fitQemuResources(
        { vcpus: 1, memoryMb: 8192, diskSizeGb: 30 },
        qemuResourceLimits(small),
        limits,
      ),
    ).toEqual({ vcpus: 2, memoryMb: 8192, diskSizeGb: 80 });
    // The server explains runners whose maximums are below the image minimums.
    expect(
      qemuResourceLimits(
        { ...small, qemu_max_disk_size_gb: 50, qemu_default_disk_size_gb: 40 },
        undefined,
        windows.minimums,
      ),
    ).toMatchObject({ minDiskSizeGb: 50, defaultDiskSizeGb: 50 });
    expect(qemuResourceLimits(null, undefined, windows.minimums)).toMatchObject(
      { minDiskSizeGb: 64, defaultDiskSizeGb: 64, defaultMemoryMb: 4096 },
    );
  });

  it("patches only changed resources", () => {
    const current = {
      name: "demo",
      credential_ids: ["a"],
      plugin_ids: [],
      qemu_vcpus: 4,
      qemu_memory_mb: 4096,
      qemu_disk_size_gb: 50,
      desktop_width: 1920,
      desktop_height: 1080,
    };
    const form = workspaceSettingsForm(current);
    expect(form.vcpus).toBe(4);
    expect(isWorkspaceSettingsChanged(current, form)).toBe(false);
    const changed = { ...form, name: " renamed ", memoryMb: 8192 };
    expect(isWorkspaceSettingsChanged(current, changed)).toBe(true);
    expect(workspaceUpdatePayload(current, changed)).toEqual({
      name: "renamed",
      credential_ids: ["a"],
      plugin_ids: [],
      qemu_memory_mb: 8192,
    });
    expect(isDesktopSizeValid(1440, 900)).toBe(true);
    expect(isDesktopSizeValid(1441, 900)).toBe(false);
  });
});

describe("image versions", () => {
  it("labels other users' workspaces by owner only", () => {
    expect(sharedWorkspaceLabel({ name: "api", owner_label: "Ada" })).toBe(
      "api",
    );
    expect(sharedWorkspaceLabel({ name: "", owner_label: "Ada" })).toBe(
      "Workspace · Ada",
    );
    expect(sharedWorkspaceLabel({ name: "" })).toBe("Workspace");
  });
});

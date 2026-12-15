import { describe, expect, it } from "vitest";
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

  const shared = {
    name: "demo",
    credential_ids: ["a"],
    plugin_ids: ["p"],
    qemu_vcpus: 4,
    qemu_memory_mb: 4096,
    qemu_disk_size_gb: 50,
    desktop_width: 1920,
    desktop_height: 1080,
    sharing: "previews" as const,
  };

  it("lets the owner change the sharing, sending it only when changed", () => {
    const owned = { ...shared, access: "owner" as const };
    const form = workspaceSettingsForm(owned);
    expect(form.sharing).toBe("previews");
    expect(workspaceUpdatePayload(owned, form)).not.toHaveProperty("sharing");
    const changed = { ...form, sharing: "use" as const };
    expect(isWorkspaceSettingsChanged(owned, changed)).toBe(true);
    expect(workspaceUpdatePayload(owned, changed)).toEqual({
      name: "demo",
      credential_ids: ["a"],
      plugin_ids: ["p"],
      sharing: "use",
    });
  });

  it("never sends what only the owner changes for a member who manages it", () => {
    const managed = { ...shared, access: "manage" as const };
    const form = {
      ...workspaceSettingsForm(managed),
      name: "renamed",
      sharing: "private" as const,
    };
    expect(workspaceUpdatePayload(managed, form)).toEqual({ name: "renamed" });
  });

  it("reads a workspace without sharing as private", () => {
    const { sharing, ...unshared } = shared;
    expect(sharing).toBe("previews");
    expect(workspaceSettingsForm(unshared).sharing).toBe("private");
  });
});

import { describe, expect, it } from "vitest";
import {
  buildRunner,
  buildRunnerSystemMetrics,
} from "@opencuria/client/types/runners.fixtures";
import {
  capCeiling,
  formatResource,
  hostCapacity,
  initialCap,
  percent,
  qemuLimitsForm,
  qemuLimitsPayload,
  qemuLimitsValid,
  runnerConnection,
  runnerSummary,
  setQemuBound,
  usageTone,
} from "./runners";

const GIB = 1024 ** 3;
const runner = buildRunner({
  qemu_min_vcpus: 1,
  qemu_default_vcpus: 2,
  qemu_max_vcpus: 8,
  qemu_min_memory_mb: 1024,
  qemu_default_memory_mb: 4096,
  qemu_max_memory_mb: 16384,
  qemu_min_disk_size_gb: 20,
  qemu_default_disk_size_gb: 50,
  qemu_max_disk_size_gb: 200,
  qemu_max_active_vcpus: 16,
  qemu_max_active_memory_mb: null,
  qemu_max_active_disk_size_gb: null,
});

describe("runnerConnection", () => {
  it("tells online, offline and never connected runners apart", () => {
    const recently = new Date(Date.now() - 5 * 60_000).toISOString();
    expect(
      runnerConnection(
        buildRunner({ status: "online", connected_at: recently }),
      ),
    ).toBe("Online · Connected 5m ago");
    expect(
      runnerConnection(buildRunner({ status: "online", connected_at: null })),
    ).toBe("Online · Connected just now");
    expect(
      runnerConnection(
        buildRunner({ status: "offline", disconnected_at: recently }),
      ),
    ).toBe("Offline · Last seen 5m ago");
    expect(
      runnerConnection(
        buildRunner({ status: "offline", disconnected_at: null }),
      ),
    ).toBe("Never connected");
  });
});

describe("usage", () => {
  it("rounds a share to whole percent and is 0 without a total", () => {
    expect(percent(1, 3)).toBe(33);
    expect(percent(2, 3)).toBe(67);
    expect(percent(5, 0)).toBe(0);
  });

  it("warns from 70 % and alarms from 90 %", () => {
    expect([69, 70, 89, 90].map(usageTone)).toEqual([
      "default",
      "warning",
      "warning",
      "danger",
    ]);
  });
});

describe("runnerSummary", () => {
  const recently = new Date(Date.now() - 5 * 60_000).toISOString();

  it("puts what an online runner runs before how long it is connected", () => {
    const online = buildRunner({
      organization_id: "org-1",
      status: "online",
      connected_at: recently,
      version: "1.4",
    });
    expect(runnerSummary(online, null)).toBe(
      "Online · Version 1.4 · Connected 5m ago",
    );
    expect(
      runnerSummary(
        online,
        buildRunnerSystemMetrics({
          cpu_usage_percent: 12.4,
          ram_used_bytes: 4 * GIB,
          ram_total_bytes: 10 * GIB,
          disk_used_bytes: 55,
          disk_total_bytes: 100,
        }),
      ),
    ).toBe(
      "Online · Version 1.4 · Connected 5m ago · CPU 12% · RAM 40% · Disk 55%",
    );
    expect(runnerSummary({ ...online, organization_id: null }, undefined)).toBe(
      "Instance · all organizations · Online · Version 1.4 · Connected 5m ago",
    );
  });

  it("puts how long a runner is gone first, and leaves out what is unknown", () => {
    const offline = buildRunner({
      organization_id: "org-1",
      status: "offline",
      disconnected_at: recently,
      version: "1.4",
    });
    expect(runnerSummary(offline, null)).toBe(
      "Offline · Last seen 5m ago · Version 1.4",
    );
    expect(
      runnerSummary(
        { ...offline, disconnected_at: null, version: "" },
        undefined,
      ),
    ).toBe("Never connected");
  });
});

describe("formatResource", () => {
  it("shows vCPUs, memory in GiB when large and storage in GiB", () => {
    expect(formatResource("vcpus", 4)).toBe("4 vCPU");
    expect(formatResource("memory", 8192)).toBe("8 GiB");
    expect(formatResource("memory", 1536)).toBe("1.5 GiB");
    expect(formatResource("memory", 512)).toBe("512 MiB");
    expect(formatResource("memory", 0)).toBe("0 MiB");
    expect(formatResource("disk", 50)).toBe("50 GiB");
  });
});

describe("QEMU limits form", () => {
  it("reads the stored bounds and caps and writes them back", () => {
    const form = qemuLimitsForm(runner);
    expect(form.ranges.memory).toEqual({
      min: 1024,
      default: 4096,
      max: 16384,
    });
    expect(form.caps).toEqual({ vcpus: 16, memory: null, disk: null });
    expect(qemuLimitsPayload(form)).toEqual({
      qemu_min_vcpus: 1,
      qemu_max_vcpus: 8,
      qemu_default_vcpus: 2,
      qemu_min_memory_mb: 1024,
      qemu_max_memory_mb: 16384,
      qemu_default_memory_mb: 4096,
      qemu_min_disk_size_gb: 20,
      qemu_max_disk_size_gb: 200,
      qemu_default_disk_size_gb: 50,
      qemu_max_active_vcpus: 16,
      qemu_max_active_memory_mb: null,
      qemu_max_active_disk_size_gb: null,
    });
  });

  it("keeps a range consistent when one bound moves", () => {
    const range = { min: 2, default: 4, max: 8 };
    expect(setQemuBound(range, "min", 6)).toEqual({
      min: 6,
      default: 6,
      max: 8,
    });
    expect(setQemuBound(range, "min", 10)).toEqual({
      min: 10,
      default: 10,
      max: 10,
    });
    expect(setQemuBound(range, "max", 3)).toEqual({
      min: 2,
      default: 3,
      max: 3,
    });
    expect(setQemuBound(range, "max", 1)).toEqual({
      min: 1,
      default: 1,
      max: 1,
    });
    expect(setQemuBound(range, "default", 20)).toEqual({
      ...range,
      default: 8,
    });
    expect(setQemuBound(range, "default", 1)).toEqual({ ...range, default: 2 });
    expect(setQemuBound(range, "default", 5)).toEqual({ ...range, default: 5 });
  });

  it("starts a cap at the default, at least the resource's floor", () => {
    expect(initialCap({ min: 1, default: 4, max: 8 }, "vcpus")).toBe(4);
    expect(initialCap({ min: 1, default: 2, max: 8 }, "disk")).toBe(5);
  });

  it("bounds a cap stepper generously", () => {
    const form = qemuLimitsForm(runner);
    expect(capCeiling(form, "vcpus", null)).toBe(32);
    expect(capCeiling(form, "vcpus", 20)).toBe(40);
    expect(
      capCeiling({ ...form, caps: { ...form.caps, vcpus: 100 } }, "vcpus", 1),
    ).toBe(100);
    const tiny = {
      ranges: { ...form.ranges, memory: { min: 1, default: 1, max: 1 } },
      caps: form.caps,
    };
    expect(capCeiling(tiny, "memory", null)).toBe(256);
  });

  it("accepts only positive whole bounds in order and positive caps", () => {
    const form = qemuLimitsForm(runner);
    expect(qemuLimitsValid(form)).toBe(true);
    const ranges = (memory: { min: number; default: number; max: number }) => ({
      ...form,
      ranges: { ...form.ranges, memory },
    });
    expect(qemuLimitsValid(ranges({ min: 0, default: 1, max: 2 }))).toBe(false);
    expect(qemuLimitsValid(ranges({ min: 2, default: 1, max: 2 }))).toBe(false);
    expect(qemuLimitsValid(ranges({ min: 1, default: 3, max: 2 }))).toBe(false);
    expect(qemuLimitsValid(ranges({ min: 1, default: 1.5, max: 2 }))).toBe(
      false,
    );
    expect(qemuLimitsValid({ ...form, caps: { ...form.caps, disk: 0 } })).toBe(
      false,
    );
    expect(qemuLimitsValid({ ...form, caps: { ...form.caps, disk: 10 } })).toBe(
      true,
    );
  });
});

describe("hostCapacity", () => {
  const metrics = buildRunnerSystemMetrics({
    ram_total_bytes: 32 * 1024 ** 3 + 5,
    disk_total_bytes: 500 * GIB + 7,
  });

  it("reads the host's capacity in the cap's unit", () => {
    expect(hostCapacity("vcpus", runner, null)).toBe(8);
    expect(hostCapacity("memory", runner, metrics)).toBe(32768);
    expect(hostCapacity("disk", runner, metrics)).toBe(500);
  });

  it("knows no memory or disk capacity without metrics", () => {
    expect(hostCapacity("memory", runner, null)).toBeNull();
    expect(hostCapacity("disk", runner, undefined)).toBeNull();
  });
});

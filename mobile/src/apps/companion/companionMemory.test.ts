import { describe, expect, it, vi } from "vitest";

const FILE = "file:///document/opencuria-companion/last-chats.json";
type Stored = Map<string, { data: string; encoding: string }>;

/**
 * The module as a fresh start of the app loads it, over a device whose
 * documents hold `stored`.
 */
async function memory(stored: Stored = new Map()) {
  vi.resetModules();
  const device = await import("../../platform/test-mocks/expo-file-system");
  for (const [uri, file] of stored) device.__files.set(uri, file);
  return { ...(await import("./companionMemory")), device };
}

describe("companionMemory", () => {
  it("remembers the last chat per account and app, across restarts", async () => {
    const first = await memory();
    expect(await first.lastCompanionChat("acct", "todo")).toBeNull();
    await first.rememberCompanionChat("acct", "todo", "s1");
    await first.rememberCompanionChat("acct", "notes", "s2");
    await first.rememberCompanionChat("other", "todo", "s3");
    expect(await first.lastCompanionChat("acct", "todo")).toBe("s1");
    expect(first.device.__files.has(FILE)).toBe(true);
    const restarted = await memory(first.device.__files);
    expect(await restarted.lastCompanionChat("acct", "todo")).toBe("s1");
    expect(await restarted.lastCompanionChat("acct", "notes")).toBe("s2");
    expect(await restarted.lastCompanionChat("other", "todo")).toBe("s3");
  });

  it("replaces an app's chat with the newer one", async () => {
    const { lastCompanionChat, rememberCompanionChat } = await memory();
    await rememberCompanionChat("acct", "todo", "s1");
    await rememberCompanionChat("acct", "todo", "s9");
    expect(await lastCompanionChat("acct", "todo")).toBe("s9");
  });

  it("keeps the 50 most recently used apps", async () => {
    vi.useFakeTimers({ now: 1_000 });
    const { lastCompanionChat, rememberCompanionChat, device } = await memory();
    for (let index = 0; index < 51; index += 1) {
      vi.setSystemTime(1_000 + index);
      await rememberCompanionChat("acct", `app-${String(index)}`, "s");
    }
    vi.useRealTimers();
    expect(await lastCompanionChat("acct", "app-0")).toBeNull();
    expect(await lastCompanionChat("acct", "app-1")).toBe("s");
    expect(await lastCompanionChat("acct", "app-50")).toBe("s");
    const saved = JSON.parse(device.__files.get(FILE)?.data ?? "{}") as object;
    expect(Object.keys(saved)).toHaveLength(50);
  });

  it("starts empty with an unreadable file", async () => {
    const { lastCompanionChat } = await memory(
      new Map([[FILE, { data: "{", encoding: "utf8" }]]),
    );
    expect(await lastCompanionChat("acct", "todo")).toBeNull();
  });

  it("still remembers for this run when saving fails", async () => {
    const { lastCompanionChat, rememberCompanionChat, device } = await memory();
    vi.spyOn(device.File.prototype, "write").mockImplementation(() => {
      throw new Error("Disk full");
    });
    await expect(
      rememberCompanionChat("acct", "todo", "s1"),
    ).resolves.toBeUndefined();
    expect(await lastCompanionChat("acct", "todo")).toBe("s1");
    expect(device.__files.has(FILE)).toBe(false);
    vi.restoreAllMocks();
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentActivitySnapshot } from "@opencuria/client/types/account";

/** The native Live Activity of `expo-widgets`, recorded. */
const native = vi.hoisted(() => {
  class Instance {
    readonly calls: unknown[][] = [];
    constructor(readonly id: string) {}
    getId() {
      return this.id;
    }
    update(...args: unknown[]) {
      this.calls.push(["update", ...args]);
      return Promise.resolve();
    }
    end(...args: unknown[]) {
      this.calls.push(["end", ...args]);
      return Promise.resolve();
    }
  }
  return {
    Instance,
    widgets: true,
    running: [] as Instance[],
    started: [] as unknown[][],
    startTokenListeners: new Set<
      (event: { activityPushToStartToken: string }) => void
    >(),
  };
});
vi.mock("expo", () => ({
  requireOptionalNativeModule: (name: string) =>
    name === "ExpoWidgets" && native.widgets ? {} : null,
}));
vi.mock("expo-widgets", () => ({
  addPushToStartTokenListener: (
    listener: (event: { activityPushToStartToken: string }) => void,
  ) => {
    native.startTokenListeners.add(listener);
    return { remove: () => native.startTokenListeners.delete(listener) };
  },
}));
vi.mock("./AgentActivity", () => ({
  AgentActivity: {
    getInstances: () => native.running,
    start: (...args: unknown[]) => {
      native.started.push(args);
      return new native.Instance("started");
    },
  },
}));

const IDS = {
  deviceId: "11111111-1111-4111-8111-111111111111",
  organizationId: "22222222-2222-4222-8222-222222222222",
  sessionId: "33333333-3333-4333-8333-333333333333",
  workspaceId: "44444444-4444-4444-8444-444444444444",
};
const NOW = new Date("2026-12-07T12:00:00Z");

function snapshot(rows: number): AgentActivitySnapshot {
  const row = {
    sessionId: IDS.sessionId,
    workspaceId: IDS.workspaceId,
    title: "Build feature",
    workspaceName: "Workspace",
    phase: "running" as const,
    finishedAt: null,
  };
  return {
    deviceId: IDS.deviceId,
    organizationId: IDS.organizationId,
    activeCount: rows,
    finishedCount: 0,
    activities: Array.from({ length: rows }, (_, index) => ({
      ...row,
      sessionId: index ? "55555555-5555-4555-8555-555555555555" : row.sessionId,
    })),
    updatedAt: NOW.toISOString(),
  };
}

async function load() {
  vi.resetModules();
  const { liveActivities } = await import("./liveActivity");
  return liveActivities;
}

beforeEach(() => {
  vi.useFakeTimers({ now: NOW });
  native.widgets = true;
  native.running = [];
  native.started = [];
  native.startTokenListeners.clear();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("liveActivities (iOS)", () => {
  it("is available with the widgets module only", async () => {
    expect((await load()).available).toBe(true);
    native.widgets = false;
    expect((await load()).available).toBe(false);
  });

  it("starts an activity that opens the first chat and never goes stale", async () => {
    const handle = await (await load()).start(snapshot(2));
    expect(handle.id).toBe("started");
    expect(native.started).toEqual([
      [
        snapshot(2),
        `opencuria:///?deviceId=${IDS.deviceId}&organizationId=${IDS.organizationId}` +
          `&workspaceId=${IDS.workspaceId}&sessionId=${IDS.sessionId}`,
      ],
    ]);
  });

  it("starts an activity without a link when no chat is listed", async () => {
    await (await load()).start(snapshot(0));
    expect(native.started).toEqual([[snapshot(0), undefined]]);
  });

  it("updates without a stale date and ends at once", async () => {
    native.running = [new native.Instance("a")];
    const [handle] = await (await load()).instances();
    if (!handle) throw new Error("No running activity.");
    expect(handle.id).toBe("a");
    await handle.update(snapshot(1));
    await handle.end();
    expect(native.running[0]?.calls).toEqual([
      ["update", snapshot(1)],
      ["end", "immediate", undefined, NOW],
    ]);
  });

  it("passes on push-to-start tokens until unsubscribed, skipping empty ones", async () => {
    const tokens: string[] = [];
    const stop = (await load()).onStartToken((token) => tokens.push(token));
    await vi.waitFor(() => {
      expect(native.startTokenListeners.size).toBe(1);
    });
    const emit = (activityPushToStartToken: string) => {
      for (const listener of [...native.startTokenListeners])
        listener({ activityPushToStartToken });
    };
    emit("");
    emit("start-1");
    stop();
    emit("start-2");
    expect(tokens).toEqual(["start-1"]);
    expect(native.startTokenListeners.size).toBe(0);
  });

  it("listens for no push-to-start token without the widgets module, or once stopped at once", async () => {
    native.widgets = false;
    (await load()).onStartToken(() => undefined)();
    native.widgets = true;
    (await load()).onStartToken(() => undefined)();
    await vi.dynamicImportSettled();
    expect(native.startTokenListeners.size).toBe(0);
  });
});

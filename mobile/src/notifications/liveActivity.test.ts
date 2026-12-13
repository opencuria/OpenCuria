import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentActivitySnapshot } from "@opencuria/client/types/account";

/** The native Live Activity of `expo-widgets`, recorded. */
const native = vi.hoisted(() => {
  class Instance {
    readonly calls: unknown[][] = [];
    readonly tokenListeners = new Set<(event: { pushToken: string }) => void>();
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
    getPushToken() {
      return Promise.resolve("token-1");
    }
    addPushTokenListener(listener: (event: { pushToken: string }) => void) {
      this.tokenListeners.add(listener);
      return { remove: () => this.tokenListeners.delete(listener) };
    }
  }
  return {
    Instance,
    widgets: true,
    running: [] as Instance[],
    started: [] as unknown[][],
  };
});
vi.mock("expo", () => ({
  requireOptionalNativeModule: (name: string) =>
    name === "ExpoWidgets" && native.widgets ? {} : null,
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
const IN_TEN_MINUTES = new Date("2026-12-07T12:10:00Z");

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

  it("starts an activity that opens the first chat and goes stale in ten minutes", async () => {
    const handle = await (await load()).start(snapshot(2));
    expect(handle.id).toBe("started");
    expect(native.started).toEqual([
      [
        snapshot(2),
        `opencuria:///?deviceId=${IDS.deviceId}&organizationId=${IDS.organizationId}` +
          `&workspaceId=${IDS.workspaceId}&sessionId=${IDS.sessionId}`,
        IN_TEN_MINUTES,
      ],
    ]);
  });

  it("starts an activity without a link when no chat is listed", async () => {
    await (await load()).start(snapshot(0));
    expect(native.started).toEqual([[snapshot(0), undefined, IN_TEN_MINUTES]]);
  });

  it("updates with a new stale date and ends at once", async () => {
    native.running = [new native.Instance("a")];
    const [handle] = await (await load()).instances();
    if (!handle) throw new Error("No running activity.");
    expect(handle.id).toBe("a");
    await handle.update(snapshot(1));
    await handle.end();
    expect(native.running[0]?.calls).toEqual([
      ["update", snapshot(1), IN_TEN_MINUTES],
      ["end", "immediate", undefined, NOW],
    ]);
    await expect(handle.token()).resolves.toBe("token-1");
  });

  it("passes on new push tokens until unsubscribed, skipping empty ones", async () => {
    const instance = new native.Instance("a");
    native.running = [instance];
    const [handle] = await (await load()).instances();
    if (!handle) throw new Error("No running activity.");
    const tokens: string[] = [];
    const stop = handle.onToken((token) => tokens.push(token));
    const emit = (pushToken: string) => {
      for (const listener of [...instance.tokenListeners])
        listener({ pushToken });
    };
    emit("");
    emit("token-2");
    stop();
    emit("token-3");
    expect(tokens).toEqual(["token-2"]);
    expect(instance.tokenListeners.size).toBe(0);
  });
});

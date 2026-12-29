import { afterEach, describe, expect, it, vi } from "vitest";
import type { AgentActivitySnapshot } from "@opencuria/client/types/account";

type StartTokenListener = (event: { token: string }) => void;

const app = vi.hoisted(() => ({
  os: "ios",
  version: "26.1",
  module: null as Record<string, unknown> | null,
}));
vi.mock("expo", () => ({
  requireOptionalNativeModule: (name: string) =>
    name === "OpenCuriaPush" ? app.module : null,
}));
vi.mock("react-native", () => ({
  Platform: {
    get OS() {
      return app.os;
    },
    get Version() {
      return app.version;
    },
  },
}));

const snapshot: AgentActivitySnapshot = {
  deviceId: "11111111-1111-4111-8111-111111111111",
  organizationId: "22222222-2222-4222-8222-222222222222",
  activeCount: 0,
  finishedCount: 0,
  activities: [],
  updatedAt: "2026-12-07T12:00:00Z",
  staleAt: null,
  dismissedAt: null,
};
const destination = {
  deviceId: snapshot.deviceId,
  apiBaseUrl: "https://curia.example/api/v1",
  proxyUrl: "https://push.example.test",
  serverKey: "server-key",
  environment: "production" as const,
};

/** The display of a build whose push module has these functions. */
async function load(os: "ios" | "android", module: typeof app.module) {
  app.os = os;
  app.module = module;
  vi.resetModules();
  return (await import("./liveActivity")).liveActivities;
}

function pushModule() {
  const listeners = new Set<StartTokenListener>();
  return {
    listeners,
    configureActivity: vi.fn(() => Promise.resolve()),
    showActivity: vi.fn(() => Promise.resolve()),
    stopActivity: vi.fn(() => Promise.resolve()),
    isActivityAllowed: vi.fn(() => Promise.resolve(false)),
    addListener: vi.fn((_event: string, listener: StartTokenListener) => {
      listeners.add(listener);
      return { remove: () => listeners.delete(listener) };
    }),
  };
}

afterEach(() => {
  vi.clearAllMocks();
});

describe("liveActivities", () => {
  it("hands states to the native module as the JSON the server pushes", async () => {
    const native = pushModule();
    const live = await load("ios", native);
    expect(live).toMatchObject({ available: true, isNotification: false });
    await live.configure(destination);
    await live.show(snapshot);
    await live.stop(snapshot.deviceId);
    expect(native.configureActivity).toHaveBeenCalledWith(destination);
    expect(native.showActivity).toHaveBeenCalledWith(JSON.stringify(snapshot));
    expect(native.stopActivity).toHaveBeenCalledWith(snapshot.deviceId);
    await expect(live.isAllowed()).resolves.toBe(false);
  });

  it("passes push-to-start tokens on until unsubscribed", async () => {
    const native = pushModule();
    const live = await load("ios", native);
    const listener = vi.fn();
    const stop = live.onStartToken(listener);
    for (const send of native.listeners) send({ token: "start" });
    expect(listener).toHaveBeenCalledWith("start");
    stop();
    expect(native.listeners.size).toBe(0);
  });

  it.each([
    ["17.1", false],
    ["17.2.1", true],
    ["26.0", true],
  ])("can be started by the server on iOS %s: %s", async (version, starts) => {
    app.version = version;
    const live = await load("ios", pushModule());
    expect(live.startsRemotely).toBe(starts);
  });

  it("is a notification without push-to-start on Android", async () => {
    const native = pushModule();
    const live = await load("android", native);
    expect(live).toMatchObject({
      available: true,
      isNotification: true,
      startsRemotely: false,
    });
    live.onStartToken(vi.fn())();
    expect(native.addListener).not.toHaveBeenCalled();
  });

  it.each([null, {}])(
    "does nothing in a build whose push module cannot show one (%j)",
    async (module) => {
      const live = await load("ios", module);
      expect(live.available).toBe(false);
      await live.configure(destination);
      await live.show(snapshot);
      await live.stop(snapshot.deviceId);
      live.onStartToken(vi.fn())();
    },
  );
});

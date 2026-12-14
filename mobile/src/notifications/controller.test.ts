import { describe, expect, it, vi } from "vitest";
import type { AgentActivitySnapshot } from "@opencuria/client/types/account";
import type { MobileDevice } from "@opencuria/client/types/account";
import {
  NotificationController,
  type NotificationClient,
  type PreferenceStorage,
} from "./controller";
import type { NativeNotifications } from "./native";
import type { LiveActivityHandle } from "./liveActivity.types";
import type { NotificationTarget } from "./target";
import type { ProxyRegistration, PushProxy } from "./pushProxy";

const PROXY_URL = "https://push.example.test";
const API_BASE_URL = "https://curia.example/api/v1";

const deviceId = "11111111-1111-4111-8111-111111111111";
const organizationId = "22222222-2222-4222-8222-222222222222";
const row = {
  sessionId: "33333333-3333-4333-8333-333333333333",
  workspaceId: "44444444-4444-4444-8444-444444444444",
  title: "Build feature",
  workspaceName: "Workspace",
  phase: "running" as const,
  finishedAt: null,
};
const snapshot: AgentActivitySnapshot = {
  deviceId,
  organizationId,
  activeCount: 1,
  finishedCount: 0,
  activities: [row],
  updatedAt: new Date().toISOString(),
};
/** The run finished and nobody has read its chat yet. */
const checkedOff: AgentActivitySnapshot = {
  ...snapshot,
  activeCount: 0,
  finishedCount: 1,
  activities: [
    { ...row, phase: "completed", finishedAt: "2026-12-01T12:00:00Z" },
  ],
};
/** The chat was read, or the run finished more than 30 minutes ago. */
const empty: AgentActivitySnapshot = {
  ...snapshot,
  activeCount: 0,
  finishedCount: 0,
  activities: [],
};

/** A registered listener; any payload the test fires reaches it as it is. */
interface Listener {
  deliver(payload?: unknown): void;
}

type NotificationApi = NotificationClient["notifications"];

function setup(
  preferences = { deviceId, notifications: false, liveActivities: false },
) {
  const listeners = new Map<string, Listener>();
  const cleanups: ReturnType<typeof vi.fn>[] = [];
  const listen = (name: string, deliver: (payload: never) => void) => {
    listeners.set(name, { deliver });
    const cleanup = vi.fn();
    cleanups.push(cleanup);
    return cleanup;
  };
  /** Calls the listener the controller registered under `name`. */
  const fire = (name: string, payload?: unknown) => {
    const listener = listeners.get(name);
    if (!listener) throw new Error(`no ${name} listener`);
    listener.deliver(payload);
  };
  const api = {
    capabilities: vi
      .fn<NotificationApi["capabilities"]>()
      .mockResolvedValue({ proxy_url: PROXY_URL, server_key: "server-key" }),
    registerDevice: vi
      .fn<NotificationApi["registerDevice"]>()
      .mockResolvedValue(registeredDevice()),
    unregisterDevice: vi
      .fn<NotificationApi["unregisterDevice"]>()
      .mockResolvedValue(undefined),
    activity: vi.fn<NotificationApi["activity"]>().mockResolvedValue(snapshot),
  } satisfies NotificationApi;
  const storage = {
    load: vi.fn<PreferenceStorage["load"]>().mockResolvedValue({
      ...preferences,
    }),
    save: vi.fn<PreferenceStorage["save"]>().mockResolvedValue(undefined),
  };
  const native = {
    platform: "ios",
    appId: "com.opencuria.mobile.dev",
    environment: vi.fn().mockResolvedValue("sandbox"),
    available: true,
    isActive: vi.fn().mockReturnValue(true),
    permission: vi.fn().mockResolvedValue(true),
    token: vi.fn().mockResolvedValue("device-token-a"),
    keys: vi.fn().mockResolvedValue({
      publicKey: "device-public",
      authSecret: "device-auth",
      activityKey: "device-activity-key",
    }),
    deleteKeys: vi.fn().mockResolvedValue(undefined),
    relayActivities: vi.fn().mockResolvedValue(undefined),
    reset: vi.fn().mockResolvedValue(undefined),
    onToken: vi.fn((fn: (token: string) => void) => listen("device-token", fn)),
    onActivity: vi.fn((fn: () => void) => listen("foreground", fn)),
    onResponse: vi.fn((fn: (target: NotificationTarget) => void) =>
      listen("response", fn),
    ),
  } satisfies NativeNotifications;
  const handle = {
    id: "activity-one",
    update: vi.fn().mockResolvedValue(undefined),
    end: vi.fn().mockResolvedValue(undefined),
  } satisfies LiveActivityHandle;
  let instances: LiveActivityHandle[] = [];
  const live = {
    available: true,
    instances: vi.fn(() => Promise.resolve(instances)),
    start: vi.fn(() => {
      instances = [handle];
      return Promise.resolve(handle);
    }),
    onStartToken: vi.fn((fn: (token: string) => void) =>
      listen("start-token", fn),
    ),
  };
  const client: NotificationClient = {
    api: { baseUrl: API_BASE_URL },
    notifications: api,
    realtime: {
      on: vi.fn((name: string, fn: (payload: never) => void) =>
        listen(name, fn),
      ),
    },
  };
  const proxy = {
    url: PROXY_URL,
    register: vi.fn((input: ProxyRegistration) =>
      Promise.resolve(
        `handle-${input.kind}-${input.token}-${input.server_key}`,
      ),
    ),
  } satisfies PushProxy;
  const controller = new NotificationController({
    client,
    organizationId,
    storage,
    native,
    activities: live,
    pushProxy: proxy,
  });
  return {
    controller,
    api,
    storage,
    native,
    live,
    proxy,
    handle,
    fire,
    cleanups,
    setInstances: (value: LiveActivityHandle[]) => {
      instances = value;
    },
  };
}

/** What the server answers to a device registration. */
function registeredDevice(): MobileDevice {
  return {
    id: deviceId,
    notifications_enabled: false,
    live_activities_enabled: false,
  };
}

describe("native notification lifecycle", () => {
  it("does not re-register in a loop when the native token read emits a token event", async () => {
    const harness = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    harness.native.token.mockImplementation(() => {
      if (harness.native.token.mock.calls.length < 5)
        harness.fire("device-token", "device-token-a");
      return Promise.resolve("device-token-a");
    });
    await harness.controller.start();
    await Promise.resolve();
    await Promise.resolve();
    expect(harness.native.token).toHaveBeenCalledOnce();
    expect(harness.api.registerDevice).toHaveBeenCalledOnce();
    harness.controller.dispose();
  });
  it("starts once without prompting, and enables notifications only after explicit consent", async () => {
    const harness = setup();
    await Promise.all([harness.controller.start(), harness.controller.start()]);
    expect(harness.native.onToken).toHaveBeenCalledTimes(1);
    expect(harness.native.permission).toHaveBeenCalledWith(false);
    expect(harness.native.token).not.toHaveBeenCalled();
    await harness.controller.setEnabled("notifications", true);
    expect(harness.native.permission).toHaveBeenLastCalledWith(true);
    expect(harness.proxy.register).toHaveBeenCalledWith({
      platform: "ios",
      app_id: "com.opencuria.mobile.dev",
      environment: "sandbox",
      kind: "alert",
      token: "device-token-a",
      server_key: "server-key",
    });
    expect(harness.native.keys).toHaveBeenCalledWith(deviceId);
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(deviceId, {
      platform: "ios",
      push_handle: "handle-alert-device-token-a-server-key",
      encryption_key: "device-public",
      auth_secret: "device-auth",
      notifications_enabled: true,
      live_activities_enabled: false,
      activity_start_handle: "",
      activity_key: "",
    });
    expect(harness.native.relayActivities).toHaveBeenLastCalledWith(null);
    expect(JSON.stringify(harness.api.registerDevice.mock.calls)).not.toContain(
      '"device-token-a"',
    );
    expect(harness.controller.getSnapshot().notifications).toBe(true);
    expect(harness.controller.getSnapshot().availability).toBe("available");
    harness.controller.dispose();
  });

  it("rolls back denied permission and does not create an enabled destination", async () => {
    const harness = setup();
    await harness.controller.start();
    harness.native.permission.mockResolvedValue(false);
    await harness.controller.setEnabled("notifications", true);
    expect(harness.controller.getSnapshot().notifications).toBe(false);
    expect(harness.controller.getSnapshot().error).toMatch(/device settings/);
    expect(
      harness.api.registerDevice.mock.calls.every(
        ([, data]) => !data.notifications_enabled,
      ),
    ).toBe(true);
    expect(harness.storage.save).toHaveBeenLastCalledWith(
      expect.objectContaining({ notifications: false }),
    );
    harness.controller.dispose();
  });

  it("does not register an opt-in if SecureStore cannot persist it", async () => {
    const harness = setup();
    await harness.controller.start();
    harness.storage.save.mockRejectedValueOnce(new Error("SecureStore failed"));
    await harness.controller.setEnabled("notifications", true);
    expect(harness.controller.getSnapshot().notifications).toBe(false);
    expect(harness.api.registerDevice).toHaveBeenCalledTimes(1);
    harness.controller.dispose();
  });

  it("restores running Live Activities without notification permission and hands their reporting to the native code", async () => {
    const harness = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    harness.native.permission.mockResolvedValue(false);
    await harness.controller.start();
    expect(harness.live.start).toHaveBeenCalledWith(snapshot);
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        push_handle: "",
        encryption_key: "device-public",
        live_activities_enabled: true,
        activity_key: "device-activity-key",
        activity_start_handle: "",
      }),
    );
    // The native code reports the activity's token, also in the background.
    expect(harness.native.relayActivities).toHaveBeenLastCalledWith({
      deviceId,
      apiBaseUrl: API_BASE_URL,
      proxyUrl: PROXY_URL,
      serverKey: "server-key",
      environment: "sandbox",
    });
    expect(harness.live.start.mock.invocationCallOrder[0]).toBeLessThan(
      harness.native.relayActivities.mock.invocationCallOrder.at(-1) ?? 0,
    );
    harness.controller.dispose();
    expect(
      harness.cleanups.every((cleanup) => cleanup.mock.calls.length === 1),
    ).toBe(true);
  });

  it("leaves starting the Live Activity to the server once it has a push-to-start token", async () => {
    const harness = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    harness.api.activity.mockResolvedValue(checkedOff);
    await harness.controller.start();
    harness.api.activity.mockResolvedValue(snapshot);
    harness.fire("start-token", "start-token-a");
    await vi.waitFor(() => {
      expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
        deviceId,
        expect.objectContaining({
          activity_start_handle: "handle-activity-start-token-a-server-key",
        }),
      );
    });
    await harness.controller.refresh();
    expect(harness.live.start).not.toHaveBeenCalled();
    // The same token again changes nothing.
    const registrations = harness.api.registerDevice.mock.calls.length;
    harness.fire("start-token", "start-token-a");
    await harness.controller.refresh();
    expect(harness.api.registerDevice).toHaveBeenCalledTimes(registrations + 1);
    // An activity the server started is updated while the app is open.
    harness.setInstances([harness.handle]);
    await harness.controller.refresh();
    expect(harness.handle.update).toHaveBeenLastCalledWith(snapshot);
    harness.controller.dispose();
  });

  it("keeps the newest Live Activity and ends the others", async () => {
    const harness = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    const older = { ...harness.handle, id: "older", end: vi.fn() };
    older.end.mockResolvedValue(undefined);
    harness.setInstances([older, harness.handle]);
    await harness.controller.start();
    expect(older.end).toHaveBeenCalledOnce();
    expect(harness.handle.end).not.toHaveBeenCalled();
    expect(harness.handle.update).toHaveBeenLastCalledWith(snapshot);
    expect(harness.live.start).not.toHaveBeenCalled();
    harness.controller.dispose();
    expect(harness.handle.end).toHaveBeenCalledOnce();
  });

  it("keeps the Live Activity up for checked-off runs and ends it once none are left", async () => {
    const harness = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    await harness.controller.start();
    expect(harness.live.start).toHaveBeenCalledWith(snapshot);
    // In the background the server updates it; the app reconciles on foreground.
    harness.native.isActive.mockReturnValue(false);
    harness.api.activity.mockResolvedValue(checkedOff);
    harness.fire("foreground");
    await vi.waitFor(() => {
      expect(harness.handle.update).toHaveBeenLastCalledWith(checkedOff);
    });
    expect(harness.handle.end).not.toHaveBeenCalled();
    harness.api.activity.mockResolvedValue(empty);
    await harness.controller.refresh();
    expect(harness.handle.end).toHaveBeenCalledOnce();
    expect(harness.live.start).toHaveBeenCalledOnce();
    harness.controller.dispose();
  });

  it("starts a Live Activity only for runs in progress", async () => {
    const harness = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    harness.api.activity.mockResolvedValue(checkedOff);
    await harness.controller.start();
    expect(harness.live.start).not.toHaveBeenCalled();
    harness.api.activity.mockResolvedValue(snapshot);
    harness.native.isActive.mockReturnValue(false);
    await harness.controller.refresh();
    expect(harness.live.start).not.toHaveBeenCalled();
    harness.native.isActive.mockReturnValue(true);
    await harness.controller.refresh();
    expect(harness.live.start).toHaveBeenCalledWith(snapshot);
    harness.controller.dispose();
  });

  it("points the native code at a new server key", async () => {
    const harness = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    await harness.controller.start();
    harness.api.capabilities.mockResolvedValue({
      proxy_url: PROXY_URL,
      server_key: "rotated-key",
    });
    await harness.controller.refresh();
    expect(harness.native.relayActivities).toHaveBeenLastCalledWith(
      expect.objectContaining({ deviceId, serverKey: "rotated-key" }),
    );
    harness.controller.dispose();
  });

  it("reconciles permission revocation and native device-token changes on foreground", async () => {
    const harness = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    await harness.controller.start();
    harness.native.token.mockResolvedValue("device-token-b");
    harness.fire("device-token");
    await harness.controller.refresh();
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        push_handle: "handle-alert-device-token-b-server-key",
      }),
    );
    harness.native.permission.mockResolvedValue(false);
    await harness.controller.refresh();
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        notifications_enabled: false,
        push_handle: "",
        encryption_key: "",
      }),
    );
    expect(harness.controller.getSnapshot().permissionGranted).toBe(false);
    harness.controller.dispose();
  });

  it("accepts only taps for the current installation and organization", async () => {
    const harness = setup();
    await harness.controller.start();
    const target: NotificationTarget = {
      deviceId,
      organizationId,
      workspaceId: row.workspaceId,
      sessionId: row.sessionId,
    };
    harness.fire("response", { ...target, deviceId: "other" });
    harness.fire("response", { ...target, organizationId: "other" });
    expect(harness.controller.getSnapshot().target).toBeNull();
    harness.fire("response", target);
    expect(harness.controller.getSnapshot().target).toEqual(target);
    harness.controller.consumeTarget();
    expect(harness.controller.getSnapshot().target).toBeNull();
    harness.controller.dispose();
  });

  it("does not consume a newer tap when an earlier conversation finishes loading", async () => {
    const harness = setup();
    await harness.controller.start();
    const previous: NotificationTarget = {
      deviceId,
      organizationId,
      workspaceId: row.workspaceId,
      sessionId: row.sessionId,
    };
    const latest = { ...previous, sessionId: "new-session" };
    harness.fire("response", previous);
    harness.fire("response", latest);
    harness.controller.consumeTarget(previous);
    expect(harness.controller.getSnapshot().target).toBe(latest);
    harness.controller.consumeTarget(latest);
    expect(harness.controller.getSnapshot().target).toBeNull();
    harness.controller.dispose();
  });

  it("revokes before logout and cannot be re-registered by a late listener", async () => {
    const harness = setup({
      deviceId,
      notifications: true,
      liveActivities: true,
    });
    await harness.controller.start();
    await harness.controller.revoke();
    const count = harness.api.registerDevice.mock.calls.length;
    harness.fire("device-token");
    harness.fire("start-token", "late-token");
    await harness.controller.refresh();
    expect(harness.api.unregisterDevice).toHaveBeenCalledWith(deviceId);
    expect(harness.native.deleteKeys).toHaveBeenCalledWith(deviceId);
    expect(harness.native.relayActivities).toHaveBeenLastCalledWith(null);
    expect(harness.native.reset).toHaveBeenCalledOnce();
    expect(harness.api.registerDevice).toHaveBeenCalledTimes(count);
    expect(harness.storage.save).toHaveBeenLastCalledWith({
      deviceId,
      notifications: false,
      liveActivities: false,
    });
    expect(harness.handle.end).toHaveBeenCalled();
    harness.controller.dispose();
  });

  it("revokes even if the native keys or relay cannot be cleared", async () => {
    const harness = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    await harness.controller.start();
    harness.native.deleteKeys.mockRejectedValueOnce(new Error("keychain"));
    harness.native.relayActivities.mockRejectedValueOnce(new Error("relay"));
    await harness.controller.revoke();
    expect(harness.api.unregisterDevice).toHaveBeenCalledWith(deviceId);
    expect(harness.native.reset).toHaveBeenCalledOnce();
    harness.controller.dispose();
  });

  it("syncs again when the server reports a run's status", async () => {
    const harness = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    await harness.controller.start();
    const synced = harness.api.registerDevice.mock.calls.length;
    harness.fire("harness.session_status", { status: "busy" });
    await vi.waitFor(() => {
      expect(harness.api.registerDevice).toHaveBeenCalledTimes(synced + 1);
    });
    harness.controller.dispose();
  });

  it("keeps revocation retryable if the server cannot confirm logout cleanup", async () => {
    const harness = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    await harness.controller.start();
    harness.api.unregisterDevice.mockRejectedValueOnce(new Error("offline"));
    await expect(harness.controller.revoke()).rejects.toThrow(/Reconnect/);
    expect(harness.storage.save).not.toHaveBeenCalled();
    expect(harness.native.deleteKeys).not.toHaveBeenCalled();
    await harness.controller.revoke();
    expect(harness.api.unregisterDevice).toHaveBeenCalledTimes(2);
    harness.controller.dispose();
  });

  it("revokes even with local consent off after a lost opt-in and rollback response", async () => {
    const harness = setup();
    await harness.controller.start();
    harness.api.registerDevice.mockRejectedValue(new Error("Connection lost"));
    await harness.controller.setEnabled("notifications", true);
    expect(harness.controller.getSnapshot().notifications).toBe(false);
    await harness.controller.revoke();
    expect(harness.api.unregisterDevice).toHaveBeenCalledWith(deviceId);
    expect(harness.native.reset).toHaveBeenCalledOnce();
    harness.controller.dispose();
  });
  it("asks the push proxy once per token and server key", async () => {
    const harness = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    await harness.controller.start();
    await harness.controller.refresh();
    await harness.controller.refresh();
    expect(harness.proxy.register).toHaveBeenCalledOnce();
    expect(harness.api.registerDevice).toHaveBeenCalledTimes(3);
    harness.api.capabilities.mockResolvedValue({
      proxy_url: PROXY_URL,
      server_key: "rotated-server-key",
    });
    await harness.controller.refresh();
    expect(harness.proxy.register).toHaveBeenCalledTimes(2);
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        push_handle: "handle-alert-device-token-a-rotated-server-key",
      }),
    );
    harness.controller.dispose();
  });

  it("asks the proxy again after the server rejects a registration", async () => {
    const harness = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    harness.api.registerDevice.mockRejectedValueOnce(new Error("Stale handle"));
    await harness.controller.start();
    expect(harness.controller.getSnapshot().error).toBe("Stale handle");
    await harness.controller.refresh();
    expect(harness.proxy.register).toHaveBeenCalledTimes(2);
    expect(harness.controller.getSnapshot().error).toBeNull();
    harness.controller.dispose();
  });

  it.each([
    [
      { proxy_url: "https://push.other.example", server_key: "server-key" },
      "mismatch",
      /through push\.other\.example, but this app uses push\.example\.test/,
    ],
    [{ proxy_url: null, server_key: null }, "off", /turned off/],
  ])(
    "never registers with a server that uses another proxy or none (%j)",
    async (capabilities, availability, message) => {
      const harness = setup();
      harness.api.capabilities.mockResolvedValue(capabilities);
      await harness.controller.start();
      expect(harness.controller.getSnapshot().availability).toBe(availability);
      await harness.controller.setEnabled("notifications", true);
      expect(harness.controller.getSnapshot().error).toMatch(message);
      expect(harness.controller.getSnapshot().notifications).toBe(false);
      expect(harness.proxy.register).not.toHaveBeenCalled();
      expect(harness.native.token).not.toHaveBeenCalled();
      expect(
        harness.api.registerDevice.mock.calls.every(
          ([, data]) => !data.notifications_enabled && !data.push_handle,
        ),
      ).toBe(true);
      harness.controller.dispose();
    },
  );

  it("keeps an opt-in error visible across the sync the permission prompt starts", async () => {
    const harness = setup();
    await harness.controller.start();
    const failure = "This device could not register for push notifications.";
    harness.native.token.mockRejectedValue(new Error(failure));
    // Android's permission prompt sends the app to the background and back.
    const optIn = harness.controller.setEnabled("notifications", true);
    harness.fire("foreground");
    await optIn;
    await vi.waitFor(() => {
      // start, the rollback and the foreground sync
      expect(harness.api.registerDevice).toHaveBeenCalledTimes(3);
      expect(harness.controller.getSnapshot().busy).toBe(false);
    });
    expect(harness.controller.getSnapshot()).toMatchObject({
      notifications: false,
      error: failure,
    });
    await harness.controller.refresh();
    expect(harness.controller.getSnapshot().error).toBeNull();
    harness.controller.dispose();
  });

  it("rolls back an opt-in the push proxy refuses", async () => {
    const harness = setup();
    await harness.controller.start();
    harness.proxy.register.mockRejectedValueOnce(
      new Error(
        "The push service at push.example.test does not support this app build.",
      ),
    );
    await harness.controller.setEnabled("notifications", true);
    expect(harness.controller.getSnapshot().notifications).toBe(false);
    expect(harness.controller.getSnapshot().error).toMatch(/does not support/);
    expect(harness.storage.save).toHaveBeenLastCalledWith(
      expect.objectContaining({ notifications: false }),
    );
    harness.controller.dispose();
  });
});

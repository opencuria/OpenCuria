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
    registerActivity: vi
      .fn<NotificationApi["registerActivity"]>()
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
    }),
    deleteKeys: vi.fn().mockResolvedValue(undefined),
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
    token: vi.fn().mockResolvedValue("activity-token-a"),
    onToken: vi.fn((fn: (token: string) => void) =>
      listen("activity-token", fn),
    ),
  } satisfies LiveActivityHandle;
  let instances: LiveActivityHandle[] = [];
  const live = {
    available: true,
    instances: vi.fn(() => Promise.resolve(instances)),
    start: vi.fn(() => {
      instances = [handle];
      return Promise.resolve(handle);
    }),
  };
  const client: NotificationClient = {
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
    const test = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    test.native.token.mockImplementation(() => {
      if (test.native.token.mock.calls.length < 5)
        test.fire("device-token", "device-token-a");
      return Promise.resolve("device-token-a");
    });
    await test.controller.start();
    await Promise.resolve();
    await Promise.resolve();
    expect(test.native.token).toHaveBeenCalledOnce();
    expect(test.api.registerDevice).toHaveBeenCalledOnce();
    test.controller.dispose();
  });
  it("starts once without prompting, and enables notifications only after explicit consent", async () => {
    const test = setup();
    await Promise.all([test.controller.start(), test.controller.start()]);
    expect(test.native.onToken).toHaveBeenCalledTimes(1);
    expect(test.native.permission).toHaveBeenCalledWith(false);
    expect(test.native.token).not.toHaveBeenCalled();
    await test.controller.setEnabled("notifications", true);
    expect(test.native.permission).toHaveBeenLastCalledWith(true);
    expect(test.proxy.register).toHaveBeenCalledWith({
      platform: "ios",
      app_id: "com.opencuria.mobile.dev",
      environment: "sandbox",
      kind: "alert",
      token: "device-token-a",
      server_key: "server-key",
    });
    expect(test.native.keys).toHaveBeenCalledWith(deviceId);
    expect(test.api.registerDevice).toHaveBeenLastCalledWith(deviceId, {
      platform: "ios",
      push_handle: "handle-alert-device-token-a-server-key",
      encryption_key: "device-public",
      auth_secret: "device-auth",
      notifications_enabled: true,
      live_activities_enabled: false,
    });
    expect(JSON.stringify(test.api.registerDevice.mock.calls)).not.toContain(
      '"device-token-a"',
    );
    expect(test.controller.getSnapshot().notifications).toBe(true);
    expect(test.controller.getSnapshot().availability).toBe("available");
    test.controller.dispose();
  });

  it("rolls back denied permission and does not create an enabled destination", async () => {
    const test = setup();
    await test.controller.start();
    test.native.permission.mockResolvedValue(false);
    await test.controller.setEnabled("notifications", true);
    expect(test.controller.getSnapshot().notifications).toBe(false);
    expect(test.controller.getSnapshot().error).toMatch(/device settings/);
    expect(
      test.api.registerDevice.mock.calls.every(
        ([, data]) => !data.notifications_enabled,
      ),
    ).toBe(true);
    expect(test.storage.save).toHaveBeenLastCalledWith(
      expect.objectContaining({ notifications: false }),
    );
    test.controller.dispose();
  });

  it("does not register an opt-in if SecureStore cannot persist it", async () => {
    const test = setup();
    await test.controller.start();
    test.storage.save.mockRejectedValueOnce(new Error("SecureStore failed"));
    await test.controller.setEnabled("notifications", true);
    expect(test.controller.getSnapshot().notifications).toBe(false);
    expect(test.api.registerDevice).toHaveBeenCalledTimes(1);
    test.controller.dispose();
  });

  it("restores running Live Activities without notification permission and observes token replacements", async () => {
    const test = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    test.native.permission.mockResolvedValue(false);
    await test.controller.start();
    expect(test.live.start).toHaveBeenCalledWith(snapshot);
    expect(test.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        push_handle: "",
        encryption_key: "device-public",
        live_activities_enabled: true,
      }),
    );
    expect(test.api.registerActivity).toHaveBeenLastCalledWith(
      deviceId,
      "handle-activity-activity-token-a-server-key",
    );
    test.handle.token.mockResolvedValue("activity-token-b");
    test.fire("activity-token", "activity-token-b");
    await test.controller.refresh();
    expect(test.api.registerActivity).toHaveBeenLastCalledWith(
      deviceId,
      "handle-activity-activity-token-b-server-key",
    );
    expect(test.proxy.register).toHaveBeenCalledWith(
      expect.objectContaining({ kind: "activity", environment: "sandbox" }),
    );
    test.controller.dispose();
    expect(
      test.cleanups.every((cleanup) => cleanup.mock.calls.length === 1),
    ).toBe(true);
  });

  it("keeps the Live Activity up for checked-off runs and ends it once none are left", async () => {
    const test = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    await test.controller.start();
    expect(test.live.start).toHaveBeenCalledWith(snapshot);
    // In the background the server updates it; the app reconciles on foreground.
    test.native.isActive.mockReturnValue(false);
    test.api.activity.mockResolvedValue(checkedOff);
    test.fire("foreground");
    await vi.waitFor(() => {
      expect(test.handle.update).toHaveBeenLastCalledWith(checkedOff);
    });
    expect(test.handle.end).not.toHaveBeenCalled();
    test.api.activity.mockResolvedValue(empty);
    await test.controller.refresh();
    expect(test.handle.end).toHaveBeenCalledOnce();
    expect(test.live.start).toHaveBeenCalledOnce();
    test.controller.dispose();
  });

  it("starts a Live Activity only for runs in progress", async () => {
    const test = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    test.api.activity.mockResolvedValue(checkedOff);
    await test.controller.start();
    expect(test.live.start).not.toHaveBeenCalled();
    expect(test.api.registerActivity).not.toHaveBeenCalled();
    test.api.activity.mockResolvedValue(snapshot);
    test.native.isActive.mockReturnValue(false);
    await test.controller.refresh();
    expect(test.live.start).not.toHaveBeenCalled();
    test.native.isActive.mockReturnValue(true);
    await test.controller.refresh();
    expect(test.live.start).toHaveBeenCalledWith(snapshot);
    test.controller.dispose();
  });

  it("registers the Live Activity token again when the server key changes", async () => {
    const test = setup({
      deviceId,
      notifications: false,
      liveActivities: true,
    });
    await test.controller.start();
    await test.controller.refresh();
    expect(test.api.registerActivity).toHaveBeenCalledTimes(1);
    test.api.capabilities.mockResolvedValue({
      proxy_url: PROXY_URL,
      server_key: "rotated-key",
    });
    await test.controller.refresh();
    expect(test.api.registerActivity).toHaveBeenCalledTimes(2);
    expect(test.api.registerActivity).toHaveBeenLastCalledWith(
      deviceId,
      "handle-activity-activity-token-a-rotated-key",
    );
    test.controller.dispose();
  });

  it("reconciles permission revocation and native device-token changes on foreground", async () => {
    const test = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    await test.controller.start();
    test.native.token.mockResolvedValue("device-token-b");
    test.fire("device-token");
    await test.controller.refresh();
    expect(test.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        push_handle: "handle-alert-device-token-b-server-key",
      }),
    );
    test.native.permission.mockResolvedValue(false);
    await test.controller.refresh();
    expect(test.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        notifications_enabled: false,
        push_handle: "",
        encryption_key: "",
      }),
    );
    expect(test.controller.getSnapshot().permissionGranted).toBe(false);
    test.controller.dispose();
  });

  it("accepts only taps for the current installation and organization", async () => {
    const test = setup();
    await test.controller.start();
    const target: NotificationTarget = {
      deviceId,
      organizationId,
      workspaceId: row.workspaceId,
      sessionId: row.sessionId,
    };
    test.fire("response", { ...target, deviceId: "other" });
    test.fire("response", { ...target, organizationId: "other" });
    expect(test.controller.getSnapshot().target).toBeNull();
    test.fire("response", target);
    expect(test.controller.getSnapshot().target).toEqual(target);
    test.controller.consumeTarget();
    expect(test.controller.getSnapshot().target).toBeNull();
    test.controller.dispose();
  });

  it("does not consume a newer tap when an earlier conversation finishes loading", async () => {
    const test = setup();
    await test.controller.start();
    const previous: NotificationTarget = {
      deviceId,
      organizationId,
      workspaceId: row.workspaceId,
      sessionId: row.sessionId,
    };
    const latest = { ...previous, sessionId: "new-session" };
    test.fire("response", previous);
    test.fire("response", latest);
    test.controller.consumeTarget(previous);
    expect(test.controller.getSnapshot().target).toBe(latest);
    test.controller.consumeTarget(latest);
    expect(test.controller.getSnapshot().target).toBeNull();
    test.controller.dispose();
  });

  it("revokes before logout and cannot be re-registered by a late listener", async () => {
    const test = setup({ deviceId, notifications: true, liveActivities: true });
    await test.controller.start();
    await test.controller.revoke();
    const count = test.api.registerDevice.mock.calls.length;
    test.fire("device-token");
    test.fire("activity-token", "late-token");
    await test.controller.refresh();
    expect(test.api.unregisterDevice).toHaveBeenCalledWith(deviceId);
    expect(test.native.deleteKeys).toHaveBeenCalledWith(deviceId);
    expect(test.native.reset).toHaveBeenCalledOnce();
    expect(test.api.registerDevice).toHaveBeenCalledTimes(count);
    expect(test.storage.save).toHaveBeenLastCalledWith({
      deviceId,
      notifications: false,
      liveActivities: false,
    });
    expect(test.handle.end).toHaveBeenCalled();
    test.controller.dispose();
  });

  it("keeps revocation retryable if the server cannot confirm logout cleanup", async () => {
    const test = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    await test.controller.start();
    test.api.unregisterDevice.mockRejectedValueOnce(new Error("offline"));
    await expect(test.controller.revoke()).rejects.toThrow(/Reconnect/);
    expect(test.storage.save).not.toHaveBeenCalled();
    expect(test.native.deleteKeys).not.toHaveBeenCalled();
    await test.controller.revoke();
    expect(test.api.unregisterDevice).toHaveBeenCalledTimes(2);
    test.controller.dispose();
  });

  it("revokes even with local consent off after a lost opt-in and rollback response", async () => {
    const test = setup();
    await test.controller.start();
    test.api.registerDevice.mockRejectedValue(new Error("Connection lost"));
    await test.controller.setEnabled("notifications", true);
    expect(test.controller.getSnapshot().notifications).toBe(false);
    await test.controller.revoke();
    expect(test.api.unregisterDevice).toHaveBeenCalledWith(deviceId);
    expect(test.native.reset).toHaveBeenCalledOnce();
    test.controller.dispose();
  });
  it("asks the push proxy once per token and server key", async () => {
    const test = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    await test.controller.start();
    await test.controller.refresh();
    await test.controller.refresh();
    expect(test.proxy.register).toHaveBeenCalledOnce();
    expect(test.api.registerDevice).toHaveBeenCalledTimes(3);
    test.api.capabilities.mockResolvedValue({
      proxy_url: PROXY_URL,
      server_key: "rotated-server-key",
    });
    await test.controller.refresh();
    expect(test.proxy.register).toHaveBeenCalledTimes(2);
    expect(test.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        push_handle: "handle-alert-device-token-a-rotated-server-key",
      }),
    );
    test.controller.dispose();
  });

  it("asks the proxy again after the server rejects a registration", async () => {
    const test = setup({
      deviceId,
      notifications: true,
      liveActivities: false,
    });
    test.api.registerDevice.mockRejectedValueOnce(new Error("Stale handle"));
    await test.controller.start();
    expect(test.controller.getSnapshot().error).toBe("Stale handle");
    await test.controller.refresh();
    expect(test.proxy.register).toHaveBeenCalledTimes(2);
    expect(test.controller.getSnapshot().error).toBeNull();
    test.controller.dispose();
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
      const test = setup();
      test.api.capabilities.mockResolvedValue(capabilities);
      await test.controller.start();
      expect(test.controller.getSnapshot().availability).toBe(availability);
      await test.controller.setEnabled("notifications", true);
      expect(test.controller.getSnapshot().error).toMatch(message);
      expect(test.controller.getSnapshot().notifications).toBe(false);
      expect(test.proxy.register).not.toHaveBeenCalled();
      expect(test.native.token).not.toHaveBeenCalled();
      expect(
        test.api.registerDevice.mock.calls.every(
          ([, data]) => !data.notifications_enabled && !data.push_handle,
        ),
      ).toBe(true);
      test.controller.dispose();
    },
  );

  it("keeps an opt-in error visible across the sync the permission prompt starts", async () => {
    const test = setup();
    await test.controller.start();
    const failure = "This device could not register for push notifications.";
    test.native.token.mockRejectedValue(new Error(failure));
    // Android's permission prompt sends the app to the background and back.
    const optIn = test.controller.setEnabled("notifications", true);
    test.fire("foreground");
    await optIn;
    await vi.waitFor(() => {
      // start, the rollback and the foreground sync
      expect(test.api.registerDevice).toHaveBeenCalledTimes(3);
      expect(test.controller.getSnapshot().busy).toBe(false);
    });
    expect(test.controller.getSnapshot()).toMatchObject({
      notifications: false,
      error: failure,
    });
    await test.controller.refresh();
    expect(test.controller.getSnapshot().error).toBeNull();
    test.controller.dispose();
  });

  it("rolls back an opt-in the push proxy refuses", async () => {
    const test = setup();
    await test.controller.start();
    test.proxy.register.mockRejectedValueOnce(
      new Error(
        "The push service at push.example.test does not support this app build.",
      ),
    );
    await test.controller.setEnabled("notifications", true);
    expect(test.controller.getSnapshot().notifications).toBe(false);
    expect(test.controller.getSnapshot().error).toMatch(/does not support/);
    expect(test.storage.save).toHaveBeenLastCalledWith(
      expect.objectContaining({ notifications: false }),
    );
    test.controller.dispose();
  });
});

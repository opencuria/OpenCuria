import { describe, expect, it, vi } from "vitest";
import {
  API_BASE_URL,
  LIVE,
  PROXY_URL,
  deviceId,
  organizationId,
  row,
  setup,
  snapshot,
} from "./controller.fixtures";
import type { NotificationTarget } from "./target";

describe("native notification lifecycle", () => {
  it("does not re-register in a loop when the native token read emits a token event", async () => {
    const harness = setup({ notifications: true });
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
      remote_start_handle: "",
      activity_key: "",
      activity_encryption_key: "",
      activity_auth_secret: "",
    });
    expect(harness.live.stop).toHaveBeenCalled();
    expect(harness.live.show).not.toHaveBeenCalled();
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
    harness.native.permission.mockResolvedValue("denied");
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

  it("shows the server's state without notification permission and leaves the rest to the native code", async () => {
    const harness = setup(LIVE);
    harness.native.permission.mockResolvedValue("denied");
    await harness.controller.start();
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        push_handle: "",
        encryption_key: "device-public",
        live_activities_enabled: true,
        activity_key: "device-activity-key",
        activity_encryption_key: "activity-public",
        activity_auth_secret: "activity-auth",
        remote_start_handle: "",
      }),
    );
    // First where to report the activity, then what it shows.
    expect(harness.live.configure).toHaveBeenLastCalledWith({
      deviceId,
      apiBaseUrl: API_BASE_URL,
      proxyUrl: PROXY_URL,
      serverKey: "server-key",
      environment: "sandbox",
    });
    expect(harness.live.show).toHaveBeenLastCalledWith(snapshot);
    expect(harness.live.configure.mock.invocationCallOrder[0]).toBeLessThan(
      harness.live.show.mock.invocationCallOrder[0] ?? 0,
    );
    harness.controller.dispose();
    expect(
      harness.cleanups.every((cleanup) => cleanup.mock.calls.length === 1),
    ).toBe(true);
    // Offline or closed, the server keeps the activity current.
    expect(harness.live.stop).not.toHaveBeenCalled();
  });

  it("lets the server start an activity only if the user wants that", async () => {
    const harness = setup(LIVE);
    await harness.controller.start();
    harness.fire("start-token", "start-token-a");
    await harness.controller.refresh();
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({ remote_start_handle: "" }),
    );
    await harness.controller.setEnabled("liveActivityStarts", true);
    expect(harness.native.permission).toHaveBeenLastCalledWith(false);
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        remote_start_handle: "handle-activity-start-token-a-server-key",
      }),
    );
    expect(harness.controller.getSnapshot().liveActivityStarts).toBe(true);
    harness.controller.dispose();
  });

  it("registers a push-to-start token once", async () => {
    const harness = setup({ ...LIVE, liveActivityStarts: true });
    await harness.controller.start();
    harness.fire("start-token", "start-token-a");
    await vi.waitFor(() => {
      expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
        deviceId,
        expect.objectContaining({
          remote_start_handle: "handle-activity-start-token-a-server-key",
        }),
      );
    });
    const registrations = harness.api.registerDevice.mock.calls.length;
    harness.fire("start-token", "start-token-a");
    await harness.controller.refresh();
    expect(harness.api.registerDevice).toHaveBeenCalledTimes(registrations + 1);
    harness.controller.dispose();
  });

  it("points the native code at a new server key", async () => {
    const harness = setup(LIVE);
    await harness.controller.start();
    harness.api.capabilities.mockResolvedValue({
      proxy_url: PROXY_URL,
      server_key: "rotated-key",
    });
    await harness.controller.refresh();
    expect(harness.live.configure).toHaveBeenLastCalledWith(
      expect.objectContaining({ deviceId, serverKey: "rotated-key" }),
    );
    harness.controller.dispose();
  });

  it("takes the activity off the screen when Live Activities are turned off", async () => {
    const harness = setup(LIVE);
    await harness.controller.start();
    await harness.controller.setEnabled("liveActivities", false);
    expect(harness.live.stop.mock.calls).toEqual([[deviceId]]);
    const shown = harness.live.show.mock.calls.length;
    harness.fire("harness.session_status", { status: "busy" });
    await harness.controller.refresh();
    expect(harness.live.show).toHaveBeenCalledTimes(shown);
    harness.controller.dispose();
  });

  it("explains why Live Activities stay off when the system refuses them", async () => {
    const harness = setup();
    harness.live.isAllowed.mockResolvedValue(false);
    await harness.controller.start();
    await harness.controller.setEnabled("liveActivities", true);
    expect(harness.controller.getSnapshot()).toMatchObject({
      liveActivities: false,
      error: "Allow Live Activities for OpenCuria in your device settings.",
    });
    expect(harness.live.configure).not.toHaveBeenCalled();
    harness.controller.dispose();
  });

  it("needs the notification permission and an alert handle where the display is a notification", async () => {
    const harness = setup(undefined, true);
    await harness.controller.start();
    await harness.controller.setEnabled("liveActivities", true);
    expect(harness.native.permission).toHaveBeenLastCalledWith(true);
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        push_handle: "handle-alert-device-token-a-server-key",
        notifications_enabled: false,
        live_activities_enabled: true,
      }),
    );
    harness.native.permission.mockResolvedValue("denied");
    await harness.controller.refresh();
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({ live_activities_enabled: false }),
    );
    harness.controller.dispose();
  });

  it("reconciles permission revocation and native device-token changes on foreground", async () => {
    const harness = setup({ notifications: true });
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
    harness.native.permission.mockResolvedValue("denied");
    await harness.controller.refresh();
    expect(harness.api.registerDevice).toHaveBeenLastCalledWith(
      deviceId,
      expect.objectContaining({
        notifications_enabled: false,
        push_handle: "",
        encryption_key: "",
      }),
    );
    expect(harness.controller.getSnapshot().permission).toBe("denied");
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

  it("stops waiting for a locked keychain when it is disposed", async () => {
    const harness = setup(LIVE);
    const locked = Promise.withResolvers<never>();
    harness.storage.load.mockReturnValue(locked.promise);
    const started = harness.controller.start();
    await vi.waitFor(() => {
      expect(harness.storage.load).toHaveBeenCalled();
    });
    const signal = harness.storage.load.mock.calls[0]?.[0];
    expect(signal?.aborted).toBe(false);
    harness.controller.dispose();
    expect(signal?.aborted).toBe(true);
    locked.reject(new Error("Stopped waiting for the keychain."));
    await started;
    expect(harness.api.capabilities).not.toHaveBeenCalled();
    expect(harness.controller.getSnapshot().error).toBeNull();
  });

  it("shows the new state once for a burst of realtime events, without registering again", async () => {
    const harness = setup(LIVE);
    await harness.controller.start();
    const registrations = harness.api.registerDevice.mock.calls.length;
    const idle = { ...snapshot, activeCount: 0, activities: [] };
    harness.api.activity.mockResolvedValue(idle);
    harness.fire("harness.session_status", { status: "idle" });
    harness.fire("harness.conversations_changed", {});
    harness.fire("harness.permission_required", {});
    await vi.waitFor(() => {
      expect(harness.live.show).toHaveBeenLastCalledWith(idle);
    });
    expect(harness.api.activity).toHaveBeenCalledTimes(2);
    expect(harness.api.registerDevice).toHaveBeenCalledTimes(registrations);
    // The next event refreshes again.
    harness.fire("harness.session_status", { status: "busy" });
    await vi.waitFor(() => {
      expect(harness.api.activity).toHaveBeenCalledTimes(3);
    });
    harness.controller.dispose();
  });

  it("asks the push proxy once per token and server key", async () => {
    const harness = setup({ notifications: true });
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
    const harness = setup({ notifications: true });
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

import { describe, expect, it, vi } from "vitest";
import { LIVE, deviceId, setup } from "./controller.fixtures";

describe("leaving an account", () => {
  it("revokes before logout and cannot be re-registered by a late listener", async () => {
    const harness = setup({ notifications: true, liveActivities: true });
    await harness.controller.start();
    await harness.controller.revoke();
    const count = harness.api.registerDevice.mock.calls.length;
    harness.fire("device-token");
    harness.fire("start-token", "late-token");
    await harness.controller.refresh();
    expect(harness.api.unregisterDevice).toHaveBeenCalledWith(deviceId);
    expect(harness.native.deleteKeys).toHaveBeenCalledWith(deviceId);
    expect(harness.live.stop).toHaveBeenCalledOnce();
    expect(harness.native.reset).toHaveBeenCalledOnce();
    expect(harness.api.registerDevice).toHaveBeenCalledTimes(count);
    // The next sign-in, or the way back to this organization, finds the
    // user's choice as it was.
    expect(harness.storage.save).not.toHaveBeenCalled();
    harness.controller.dispose();
  });

  it("registers again when the user stays signed in after all", async () => {
    const harness = setup(LIVE);
    await harness.controller.start();
    await harness.controller.revoke();
    harness.fire("harness.session_status", { status: "busy" });
    harness.api.registerDevice.mockClear();
    harness.live.show.mockClear();
    harness.controller.restore();
    await vi.waitFor(() => {
      expect(harness.live.show).toHaveBeenCalled();
    });
    expect(harness.api.registerDevice).toHaveBeenCalledOnce();
    harness.live.show.mockClear();
    harness.fire("harness.session_status", { status: "idle" });
    await vi.waitFor(() => {
      expect(harness.live.show).toHaveBeenCalled();
    });
    harness.controller.dispose();
  });

  it("revokes even if the native keys or activity cannot be cleared", async () => {
    const harness = setup({ liveActivities: true });
    await harness.controller.start();
    harness.native.deleteKeys.mockRejectedValueOnce(new Error("keychain"));
    harness.live.stop.mockRejectedValueOnce(new Error("activity"));
    await harness.controller.revoke();
    expect(harness.api.unregisterDevice).toHaveBeenCalledWith(deviceId);
    expect(harness.native.reset).toHaveBeenCalledOnce();
    harness.controller.dispose();
  });

  it("keeps revocation retryable if the server cannot confirm logout cleanup", async () => {
    const harness = setup({ notifications: true });
    await harness.controller.start();
    harness.api.unregisterDevice.mockRejectedValueOnce(new Error("offline"));
    await expect(harness.controller.revoke()).rejects.toThrow(/Reconnect/);
    expect(harness.storage.save).not.toHaveBeenCalled();
    expect(harness.native.deleteKeys).not.toHaveBeenCalled();
    await harness.controller.revoke();
    expect(harness.api.unregisterDevice).toHaveBeenCalledTimes(2);
    harness.controller.dispose();
  });

  it("registers again after a revocation whose answer was lost", async () => {
    const harness = setup({ notifications: true });
    await harness.controller.start();
    harness.api.registerDevice.mockClear();
    harness.api.unregisterDevice.mockRejectedValueOnce(new Error("offline"));
    await expect(harness.controller.revoke()).rejects.toThrow(/Reconnect/);
    await vi.waitFor(() => {
      expect(harness.api.registerDevice).toHaveBeenCalledOnce();
    });
    harness.controller.dispose();
  });

  it("follows the runs again after a revocation that failed", async () => {
    const harness = setup(LIVE);
    await harness.controller.start();
    harness.api.unregisterDevice.mockImplementationOnce(() => {
      harness.fire("harness.session_status", { status: "busy" });
      return Promise.reject(new Error("offline"));
    });
    await expect(harness.controller.revoke()).rejects.toThrow(/Reconnect/);
    await vi.waitFor(() => {
      expect(harness.api.activity).toHaveBeenCalledTimes(2);
    });
    harness.fire("harness.session_status", { status: "idle" });
    await vi.waitFor(() => {
      expect(harness.api.activity).toHaveBeenCalledTimes(3);
    });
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
});

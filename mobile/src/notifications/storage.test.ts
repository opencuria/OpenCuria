import { createHash } from "node:crypto";
import { beforeEach, describe, expect, it } from "vitest";
import { __values } from "../platform/test-mocks/expo-secure-store";
import { NotificationStorage } from "./storage";

const SCOPE = "https://oc.test:7:org-1";
const KEY = `opencuria.notifications.${createHash("sha256").update(SCOPE).digest("hex")}`;
const DEVICE = "6a1d0f6e-6f8a-4c5e-9a0b-3d2f1e4c5b6a";

beforeEach(() => {
  __values.clear();
});

describe("NotificationStorage", () => {
  it("starts opted out with a new random installation ID and keeps it", async () => {
    const storage = new NotificationStorage(SCOPE);
    const first = await storage.load();
    expect(first).toEqual({
      deviceId: expect.stringMatching(/^[0-9a-f-]{36}$/) as unknown,
      notifications: false,
      liveActivities: false,
      liveActivityStarts: false,
    });
    expect(JSON.parse(__values.get(KEY) ?? "null")).toEqual(first);
    await expect(storage.load()).resolves.toEqual(first);
  });

  it("stores consent per account scope under a hashed key", async () => {
    const storage = new NotificationStorage(SCOPE);
    await storage.save({
      deviceId: DEVICE,
      notifications: true,
      liveActivities: true,
      liveActivityStarts: true,
    });
    expect([...__values.keys()]).toEqual([KEY]);
    await expect(storage.load()).resolves.toEqual({
      deviceId: DEVICE,
      notifications: true,
      liveActivities: true,
      liveActivityStarts: true,
    });
    const other = await new NotificationStorage(`${SCOPE}x`).load();
    expect(other.notifications).toBe(false);
    expect(other.deviceId).not.toBe(DEVICE);
  });

  // LEGACY(first-app-records): stored before the app asked for it.
  it("asks again before the server may start Live Activities", async () => {
    const stored = {
      deviceId: DEVICE,
      notifications: true,
      liveActivities: true,
    };
    __values.set(KEY, JSON.stringify(stored));
    await expect(new NotificationStorage(SCOPE).load()).resolves.toEqual({
      ...stored,
      liveActivityStarts: false,
    });
  });

  it.each([
    ["malformed JSON", "{"],
    [
      "a device ID that is no UUID",
      JSON.stringify({
        deviceId: "device",
        notifications: true,
        liveActivities: true,
      }),
    ],
    [
      "consent that is no boolean",
      JSON.stringify({
        deviceId: DEVICE,
        notifications: "yes",
        liveActivities: true,
      }),
    ],
    [
      "missing Live Activity consent",
      JSON.stringify({ deviceId: DEVICE, notifications: true }),
    ],
  ])("cannot opt the user in with %s", async (_case, raw) => {
    __values.set(KEY, raw);
    const loaded = await new NotificationStorage(SCOPE).load();
    expect(loaded.notifications).toBe(false);
    expect(loaded.liveActivities).toBe(false);
    expect(loaded.deviceId).toMatch(/^[0-9a-f-]{36}$/);
    expect(JSON.parse(__values.get(KEY) ?? "null")).toEqual(loaded);
  });
});

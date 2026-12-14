import type { AgentActivitySnapshot } from "@opencuria/client/types/account";
import { liveActivities } from "./liveActivity";

const snapshot: AgentActivitySnapshot = {
  deviceId: "11111111-1111-4111-8111-111111111111",
  organizationId: "22222222-2222-4222-8222-222222222222",
  activeCount: 0,
  finishedCount: 0,
  activities: [],
  updatedAt: "2026-12-08T06:00:00Z",
};

describe("liveActivities on Android", () => {
  it("are unavailable and list nothing", async () => {
    expect(liveActivities.available).toBe(false);
    await expect(liveActivities.instances()).resolves.toEqual([]);
    const listener = jest.fn();
    liveActivities.onStartToken(listener)();
    expect(listener).not.toHaveBeenCalled();
  });

  it("refuse to start", async () => {
    await expect(liveActivities.start(snapshot)).rejects.toThrow(
      "Live Activities require iOS.",
    );
  });
});

import { describe, expect, it, vi } from "vitest";
import type { AgentActivitySnapshot } from "@opencuria/client/types/account";
import { LIVE, row, setup, snapshot } from "./controller.fixtures";

describe("a run just sent", () => {
  const run = {
    sessionId: row.sessionId,
    workspaceId: row.workspaceId,
    title: "Build feature",
    workspaceName: "Workspace",
  };
  const idle = {
    ...snapshot,
    activeCount: 0,
    activities: [],
    updatedAt: new Date().toISOString(),
  };
  const shownRuns = (live: { show: { mock: { calls: unknown[][] } } }) =>
    live.show.mock.calls.map(
      ([state]) => (state as AgentActivitySnapshot).activities.length,
    );

  it("shows at once, and the server's state after the request", async () => {
    const harness = setup(LIVE);
    harness.api.activity.mockResolvedValue(idle);
    await harness.controller.start();
    let answer: () => void = () => undefined;
    harness.controller.runSent(
      run,
      new Promise<void>((resolve) => {
        answer = resolve;
      }),
    );
    expect(shownRuns(harness.live)).toEqual([0, 1]);
    // A state read before the server knew the run does not hide it.
    harness.fire("harness.conversations_changed", {});
    await vi.waitFor(() => {
      expect(harness.api.activity).toHaveBeenCalledTimes(2);
    });
    await Promise.resolve();
    expect(shownRuns(harness.live)).toEqual([0, 1]);
    harness.api.activity.mockResolvedValue(snapshot);
    answer();
    await vi.waitFor(() => {
      expect(harness.live.show).toHaveBeenLastCalledWith(snapshot);
    });
    harness.controller.dispose();
  });

  it("leaves again when the message was not accepted", async () => {
    const harness = setup(LIVE);
    harness.api.activity.mockResolvedValue(idle);
    await harness.controller.start();
    harness.controller.runSent(run, Promise.reject(new Error("offline")));
    // The last known state at once, then the server's.
    await vi.waitFor(() => {
      expect(shownRuns(harness.live)).toEqual([0, 1, 0, 0]);
    });
    harness.controller.dispose();
  });

  it("leaves again without a connection to read the state with", async () => {
    const harness = setup(LIVE);
    harness.api.activity.mockResolvedValueOnce(idle);
    await harness.controller.start();
    harness.api.activity.mockRejectedValue(new Error("offline"));
    harness.controller.runSent(run, Promise.reject(new Error("offline")));
    await vi.waitFor(() => {
      expect(shownRuns(harness.live)).toEqual([0, 1, 0]);
    });
    // Offline for a while, the session has let go of its controller.
    let fail: (cause: Error) => void = () => undefined;
    harness.controller.runSent(
      run,
      new Promise((_resolve, reject) => {
        fail = reject;
      }),
    );
    harness.controller.dispose();
    fail(new Error("offline"));
    await vi.waitFor(() => {
      expect(shownRuns(harness.live)).toEqual([0, 1, 0, 1, 0]);
    });
  });

  it("keeps another run that is still being sent", async () => {
    const harness = setup(LIVE);
    harness.api.activity.mockResolvedValue(idle);
    await harness.controller.start();
    harness.controller.runSent(run, new Promise(() => undefined));
    harness.controller.runSent(run, Promise.reject(new Error("offline")));
    await vi.waitFor(() => {
      expect(harness.api.activity).toHaveBeenCalledTimes(2);
    });
    expect(shownRuns(harness.live)).toEqual([0, 1, 1]);
    harness.controller.dispose();
  });

  it("drops a state that was on its way when the request ended", async () => {
    const harness = setup(LIVE);
    harness.api.activity.mockResolvedValue(idle);
    await harness.controller.start();
    let late: (state: AgentActivitySnapshot) => void = () => undefined;
    harness.api.activity.mockReturnValueOnce(
      new Promise((resolve) => {
        late = resolve;
      }),
    );
    harness.fire("harness.conversations_changed", {});
    await vi.waitFor(() => {
      expect(harness.api.activity).toHaveBeenCalledTimes(2);
    });
    harness.api.activity.mockResolvedValue(snapshot);
    harness.controller.runSent(run, Promise.resolve());
    await Promise.resolve();
    late(idle);
    await vi.waitFor(() => {
      expect(harness.live.show).toHaveBeenLastCalledWith(snapshot);
    });
    expect(shownRuns(harness.live)).toEqual([0, 1, 1]);
    harness.controller.dispose();
  });

  it("shows nothing while Live Activities are off or unknown", async () => {
    const harness = setup();
    harness.controller.runSent(run, Promise.resolve());
    await harness.controller.start();
    harness.controller.runSent(run, Promise.resolve());
    expect(harness.live.show).not.toHaveBeenCalled();
    harness.controller.dispose();
  });
});

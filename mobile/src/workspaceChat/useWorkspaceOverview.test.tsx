import { act, renderHook } from "@testing-library/react-native";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { ExternalStore } from "../state/externalStore";
import type { OverviewContext, OverviewState } from "./workspaceOverview";
import { useWorkspaceOverview } from "./useWorkspaceOverview";

/** The account's lists: loads are recorded, the state is set by the test. */
class StoreDouble extends ExternalStore<OverviewState> {
  readonly loads: boolean[] = [];
  readonly calls: string[] = [];
  constructor(workspaces: Workspace[]) {
    super({
      workspaces,
      conversations: [],
      skills: [],
      loading: false,
      workspacesError: null,
    });
  }
  start() {
    this.calls.push("start");
  }
  stop() {
    this.calls.push("stop");
  }
  load = (_context: () => OverviewContext, background: boolean) => {
    this.loads.push(background);
    return Promise.resolve();
  };
  update = (change: (workspaces: Workspace[]) => Workspace[]) => {
    this.set({ workspaces: change(this.getSnapshot().workspaces) });
  };
  show(workspaces: Workspace[]) {
    this.set({ workspaces });
  }
}

/** The realtime connection: rooms joined and events the test sends. */
class RealtimeDouble {
  readonly rooms: string[] = [];
  readonly listeners = new Map<string, Set<unknown>>();
  readonly reconnects = new Set<() => void>();
  subscribeWorkspace(id: string) {
    this.rooms.push(id);
    return () => {
      this.rooms.splice(this.rooms.indexOf(id), 1);
    };
  }
  on(event: string, callback: (data: never) => void) {
    const set = this.listeners.get(event) ?? new Set<unknown>();
    set.add(callback);
    this.listeners.set(event, set);
    return () => set.delete(callback);
  }
  onReconnect(callback: () => void) {
    this.reconnects.add(callback);
    return () => this.reconnects.delete(callback);
  }
  send(event: string, data: unknown = {}) {
    for (const callback of this.listeners.get(event) ?? [])
      if (typeof callback === "function")
        Reflect.apply(callback, undefined, [data]);
  }
  listening() {
    return [...this.listeners.values()].reduce((sum, set) => sum + set.size, 0);
  }
}

const first = buildWorkspace({ id: "w1" });
const second = buildWorkspace({ id: "w2" });

function overview({
  locked = null,
  realtime = new RealtimeDouble(),
}: { locked?: string | null; realtime?: RealtimeDouble | null } = {}) {
  const store = new StoreDouble([second, first]);
  const setError = jest.fn();
  const loadCatalogs = jest.fn(() => Promise.resolve());
  const context = (): OverviewContext => ({
    offline: false,
    saved: null,
    lockedWorkspaceId: locked,
    initialSessionId: undefined,
  });
  const hook = renderHook(() =>
    useWorkspaceOverview({
      store,
      realtime,
      navigator: { workspaceId: "w1" },
      lockedWorkspaceId: locked,
      context,
      setError,
      loadCatalogs,
    }),
  );
  return { hook, store, realtime, setError, loadCatalogs };
}

beforeEach(() => {
  jest.useFakeTimers();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("useWorkspaceOverview", () => {
  it("runs the store while mounted and loads through it", async () => {
    const { hook, store } = overview();
    expect(store.calls).toEqual(["start"]);
    expect(hook.result.current.workspaces).toEqual([second, first]);
    await act(() => hook.result.current.loadOverview());
    await act(() => hook.result.current.refreshWorkspaces());
    expect(store.loads).toEqual([false, true]);
    const firstOnly = (rows: Workspace[]) => rows.slice(0, 1);
    act(() => {
      hook.result.current.setWorkspaces(firstOnly);
    });
    expect(hook.result.current.workspaces).toEqual([second]);
    hook.unmount();
    expect(store.calls).toEqual(["start", "stop"]);
  });

  it("follows the listed workspaces and reloads after events settle", () => {
    const { store, realtime } = overview();
    expect(realtime?.rooms.sort()).toEqual(["w1", "w2"]);
    act(() => {
      realtime?.send("workspace:status_changed");
      jest.advanceTimersByTime(100);
      realtime?.send("harness.conversations_changed");
      jest.advanceTimersByTime(100);
    });
    expect(store.loads).toEqual([]);
    act(() => {
      jest.advanceTimersByTime(80);
    });
    expect(store.loads).toEqual([true]);
    for (const event of [
      "workspace:operation_changed",
      // A changed share adds, removes or limits workspaces and their chats.
      "workspace:sharing_changed",
      "runner:online",
      "runner:offline",
    ])
      act(() => {
        realtime?.send(event);
        jest.advanceTimersByTime(180);
      });
    expect(store.loads).toEqual([true, true, true, true, true]);
  });

  it("shows the error of the workspace on screen only", () => {
    const { setError, realtime, store } = overview();
    act(() => {
      realtime?.send("workspace:error", { workspace_id: "w2", error: "Other" });
      realtime?.send("workspace:error", {
        workspace_id: "w1",
        error: "Disk full",
      });
      jest.advanceTimersByTime(180);
    });
    expect(setError.mock.calls).toEqual([["Disk full"]]);
    expect(store.loads).toEqual([true]);
  });

  it("reloads the lists and the catalogs after a reconnect", () => {
    const { realtime, loadCatalogs, store } = overview();
    act(() => {
      for (const callback of realtime?.reconnects ?? []) callback();
      jest.advanceTimersByTime(180);
    });
    expect(loadCatalogs).toHaveBeenCalledTimes(1);
    expect(store.loads).toEqual([true]);
  });

  it("joins the rooms of new workspaces and leaves them on unmount", () => {
    const { hook, store, realtime } = overview();
    act(() => {
      store.show([first, second, buildWorkspace({ id: "w3" })]);
    });
    expect(realtime?.rooms.sort()).toEqual(["w1", "w2", "w3"]);
    act(() => {
      realtime?.send("runner:online");
    });
    hook.unmount();
    expect(realtime?.rooms).toEqual([]);
    expect(realtime?.listening()).toBe(0);
    expect(realtime?.reconnects.size).toBe(0);
    // The pending reload went with it.
    act(() => {
      jest.advanceTimersByTime(500);
    });
    expect(store.loads).toEqual([]);
  });

  it("follows only the app companion's workspace", () => {
    const { realtime } = overview({ locked: "w2" });
    expect(realtime?.rooms).toEqual(["w2"]);
    const gone = overview({ locked: "w9" });
    expect(gone.realtime?.rooms).toEqual([]);
  });

  it("follows nothing while signed out", () => {
    const { hook } = overview({ realtime: null });
    expect(hook.result.current.workspaces).toHaveLength(2);
  });
});

import { act, renderHook } from "@testing-library/react-native";
import type { ScheduledTask } from "@opencuria/chat-core/scheduledTasks";
import { actAsync } from "../ui/testing.fixtures";
import { useNow, useScheduledTasks } from "./useScheduledTasks";
import {
  NOW,
  asClient,
  at,
  deps,
  flaky,
  mockClient,
  task,
} from "./scheduledTasks.fixtures";

type Listener = () => void;

/** A client whose realtime events and reconnects the test fires. */
function liveClient(tasks: ScheduledTask[]) {
  const client = mockClient(tasks);
  const events = new Map<string, Listener>();
  const reconnects: Listener[] = [];
  const offs: jest.Mock[] = [];
  const detach = () => {
    const off = jest.fn();
    offs.push(off);
    return off;
  };
  client.realtime.on.mockImplementation((name, listener) => {
    events.set(name, listener);
    return detach();
  });
  client.realtime.onReconnect.mockImplementation((listener) => {
    reconnects.push(listener);
    return detach();
  });
  return { client, events, reconnects, offs };
}

const later = task({ id: "later", name: "Later", next_run_at: at(9, 9) });
const sooner = task({ id: "sooner", name: "Sooner", next_run_at: at(4, 9) });

beforeEach(() => {
  jest.useFakeTimers({ now: NOW });
});
afterEach(() => {
  jest.useRealTimers();
});

describe("useNow", () => {
  it("ticks at its interval and stops when unmounted", () => {
    const { result, unmount } = renderHook(() => useNow(1_000));
    expect(result.current.getTime()).toBe(NOW.getTime());
    act(() => {
      jest.advanceTimersByTime(1_000);
    });
    expect(result.current.getTime()).toBe(NOW.getTime() + 1_000);
    unmount();
    expect(jest.getTimerCount()).toBe(0);
  });
});

describe("useScheduledTasks", () => {
  it("loads the tasks sorted by their next run", async () => {
    const { client } = liveClient([later, sooner]);
    const { result } = renderHook(() =>
      useScheduledTasks(asClient(client), "server:org"),
    );
    expect(result.current.loading).toBe(true);
    await actAsync(() => undefined);
    expect(result.current.tasks.map((item) => item.id)).toEqual([
      "sooner",
      "later",
    ]);
    expect(result.current).toMatchObject({
      loaded: true,
      loading: false,
      error: null,
    });
  });

  it("stays empty without a client", () => {
    const { result } = renderHook(() => useScheduledTasks(null, "offline"));
    expect(result.current).toMatchObject({
      tasks: [],
      loaded: false,
      loading: false,
    });
  });

  it("explains a failed load", async () => {
    const { client } = liveClient([]);
    client.scheduledTasks.list.mockRejectedValueOnce(new Error(""));
    const { result } = renderHook(() =>
      useScheduledTasks(asClient(client), "server:org"),
    );
    await actAsync(() => undefined);
    expect(result.current.error).toBe("Check your connection and try again.");
    client.scheduledTasks.list.mockResolvedValueOnce([deps]);
    await act(() => result.current.refresh());
    expect(result.current.error).toBeNull();
    expect(result.current.tasks).toEqual([deps]);
  });

  it("reloads once after a burst of run events or a reconnect", async () => {
    const { client, events, reconnects } = liveClient([deps]);
    renderHook(() => useScheduledTasks(asClient(client), "server:org"));
    await actAsync(() => undefined);
    expect(client.scheduledTasks.list).toHaveBeenCalledTimes(1);
    act(() => {
      events.get("harness.session_status")?.();
      jest.advanceTimersByTime(200);
      events.get("harness.conversations_changed")?.();
      jest.advanceTimersByTime(249);
    });
    expect(client.scheduledTasks.list).toHaveBeenCalledTimes(1);
    await actAsync(() => {
      jest.advanceTimersByTime(1);
    });
    expect(client.scheduledTasks.list).toHaveBeenCalledTimes(2);
    await actAsync(() => {
      reconnects[0]?.();
      jest.advanceTimersByTime(250);
    });
    expect(client.scheduledTasks.list).toHaveBeenCalledTimes(3);
  });

  it("detaches, drops answers in flight and cancels a pending reload on unmount", async () => {
    const { client, events, offs } = liveClient([deps]);
    const { result, unmount } = renderHook(() =>
      useScheduledTasks(asClient(client), "server:org"),
    );
    act(() => {
      events.get("harness.session_status")?.();
    });
    const before = result.current;
    unmount();
    await actAsync(() => {
      jest.advanceTimersByTime(1_000);
    });
    expect(offs).toHaveLength(3);
    for (const off of offs) expect(off).toHaveBeenCalledTimes(1);
    expect(client.scheduledTasks.list).toHaveBeenCalledTimes(1);
    expect(before.tasks).toEqual([]);
  });

  it("applies local changes over an answer still in flight", async () => {
    const { client } = liveClient([deps]);
    const { result } = renderHook(() =>
      useScheduledTasks(asClient(client), "server:org"),
    );
    await actAsync(() => undefined);
    let answer: (tasks: ScheduledTask[]) => void = () => undefined;
    client.scheduledTasks.list.mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.refresh();
    });
    act(() => {
      result.current.upsert({ ...sooner });
      result.current.upsert({ ...deps, next_run_at: at(10, 9) });
    });
    expect(result.current.tasks.map((item) => item.id)).toEqual([
      "sooner",
      deps.id,
    ]);
    await act(async () => {
      answer([flaky]);
      await pending;
    });
    expect(result.current.tasks.map((item) => item.id)).toEqual([
      "sooner",
      deps.id,
    ]);
    act(() => {
      result.current.remove("sooner");
    });
    expect(result.current.tasks.map((item) => item.id)).toEqual([deps.id]);
  });

  it("starts over for another scope", async () => {
    const { client } = liveClient([deps]);
    const { result, rerender } = renderHook(
      ({ scope }: { scope: string }) =>
        useScheduledTasks(asClient(client), scope),
      { initialProps: { scope: "server:org" } },
    );
    await actAsync(() => undefined);
    client.scheduledTasks.list.mockResolvedValueOnce([flaky]);
    rerender({ scope: "server:other" });
    expect(result.current.loaded).toBe(false);
    await actAsync(() => undefined);
    expect(result.current.tasks).toEqual([flaky]);
  });
});

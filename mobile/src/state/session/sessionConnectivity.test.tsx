import { act, renderHook } from "@testing-library/react-native";
import { AppState, type AppStateStatus } from "react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { AuthUser } from "@opencuria/client/types/account";
import { mockClient } from "../../settings/testUtils";
import { sessionHandles } from "./session.fixtures";
import { useConnectivity } from "./sessionConnectivity";

const mockNetwork = new Set<(connected: boolean) => void>();
jest.mock("../../offline/connectivity", () => ({
  ...jest.requireActual<typeof import("../../offline/connectivity")>(
    "../../offline/connectivity",
  ),
  watchNetwork: (listener: (connected: boolean) => void) => {
    mockNetwork.add(listener);
    return () => mockNetwork.delete(listener);
  },
}));

type RealtimeEvent = "connect" | "disconnect";

/** A client whose live connection the test opens and drops. */
function liveClient() {
  const listeners = new Map<RealtimeEvent, Set<() => void>>();
  const realtime = {
    isConnected: true,
    setActive: jest.fn(),
    on: jest.fn((event: RealtimeEvent, listener: () => void) => {
      const set = listeners.get(event) ?? new Set();
      set.add(listener);
      listeners.set(event, set);
      return () => set.delete(listener);
    }),
  };
  const me = jest.fn(() =>
    Promise.reject<AuthUser>(new TypeError("Network request failed")),
  );
  const client: OpenCuriaClient = mockClient({ realtime, auth: { me } });
  const emit = (event: RealtimeEvent) => {
    act(() => {
      for (const listener of listeners.get(event) ?? []) listener();
    });
  };
  return { client, realtime, me, emit, listeners };
}

const appListeners = new Set<(state: AppStateStatus) => void>();

beforeEach(() => {
  jest.useFakeTimers();
  mockNetwork.clear();
  appListeners.clear();
  jest.spyOn(AppState, "addEventListener").mockImplementation((_, listener) => {
    appListeners.add(listener);
    return { remove: () => appListeners.delete(listener) };
  });
  Object.defineProperty(AppState, "currentState", {
    value: "active",
    configurable: true,
  });
});

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

function setup({ offline = false } = {}) {
  const live = liveClient();
  const handles = sessionHandles();
  handles.clientRef.current = live.client;
  handles.setOffline(offline);
  handles.setUser({
    id: 7,
    email: "a@b.c",
    first_name: "",
    last_name: "",
    is_instance_admin: false,
    has_password: true,
    organizations: [],
  });
  const reconnect = jest.fn(() => Promise.resolve());
  const refreshers = { current: new Set<() => void | Promise<void>>() };
  const hook = renderHook(
    ({ isOffline }: { isOffline: boolean }) => {
      useConnectivity({
        client: live.client,
        offline: isOffline,
        setOffline: handles.setOffline,
        offlineRef: handles.offlineRef,
        userRef: handles.userRef,
        clientRef: handles.clientRef,
        generationRef: handles.generationRef,
        reconnect,
        foregroundRefreshersRef: refreshers,
      });
    },
    { initialProps: { isOffline: offline } },
  );
  return { ...live, handles, reconnect, refreshers, hook };
}

function enter(state: AppStateStatus) {
  act(() => {
    for (const listener of appListeners) listener(state);
  });
}

function network(connected: boolean) {
  act(() => {
    for (const listener of mockNetwork) listener(connected);
  });
}

async function advance(ms: number) {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(ms);
  });
}

describe("foreground realtime", () => {
  it("pauses realtime in the background and refreshes on return", () => {
    const { realtime, refreshers, reconnect } = setup();
    const refresh = jest.fn();
    const failing = jest.fn(() => Promise.reject(new Error("offline")));
    const throwing = jest.fn(() => {
      throw new Error("bug");
    });
    refreshers.current.add(throwing);
    refreshers.current.add(failing);
    refreshers.current.add(refresh);
    enter("background");
    enter("inactive");
    expect(realtime.setActive.mock.calls).toEqual([[false], [false]]);
    enter("active");
    expect(realtime.setActive).toHaveBeenLastCalledWith(true);
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(failing).toHaveBeenCalledTimes(1);
    expect(reconnect).not.toHaveBeenCalled();
  });

  it("reconnects instead of refreshing while offline, and ignores a signed-out app", () => {
    const { refreshers, reconnect, handles, realtime } = setup({
      offline: true,
    });
    const refresh = jest.fn();
    refreshers.current.add(refresh);
    enter("active");
    expect(reconnect).toHaveBeenCalled();
    expect(refresh).not.toHaveBeenCalled();
    handles.clientRef.current = null;
    realtime.setActive.mockClear();
    enter("background");
    expect(realtime.setActive).not.toHaveBeenCalled();
  });
});

describe("offline reconnect", () => {
  it("retries after growing delays while offline", async () => {
    const { reconnect } = setup({ offline: true });
    await advance(4999);
    expect(reconnect).not.toHaveBeenCalled();
    await advance(1);
    expect(reconnect).toHaveBeenCalledTimes(1);
    await advance(10_000);
    expect(reconnect).toHaveBeenCalledTimes(2);
    await advance(20_000 + 30_000 + 60_000);
    expect(reconnect).toHaveBeenCalledTimes(5);
    await advance(60_000);
    expect(reconnect).toHaveBeenCalledTimes(6);
  });

  it("reconnects at once when the network or the live connection returns", async () => {
    const { reconnect, emit } = setup({ offline: true });
    network(false);
    expect(reconnect).not.toHaveBeenCalled();
    network(true);
    expect(reconnect).toHaveBeenCalledTimes(1);
    emit("connect");
    expect(reconnect).toHaveBeenCalledTimes(2);
    await advance(4999);
    expect(reconnect).toHaveBeenCalledTimes(2);
    await advance(1);
    expect(reconnect).toHaveBeenCalledTimes(3);
  });

  it("starts over with the short delay when the network returns", async () => {
    const { reconnect } = setup({ offline: true });
    await advance(5000 + 10_000);
    expect(reconnect).toHaveBeenCalledTimes(2);
    network(true);
    expect(reconnect).toHaveBeenCalledTimes(3);
    await advance(5000);
    expect(reconnect).toHaveBeenCalledTimes(4);
  });

  it("stops retrying once back online", async () => {
    const { reconnect, handles, hook } = setup({ offline: true });
    reconnect.mockImplementation(() => {
      handles.setOffline(false);
      return Promise.resolve();
    });
    await advance(5000);
    expect(reconnect).toHaveBeenCalledTimes(1);
    await advance(60_000);
    expect(reconnect).toHaveBeenCalledTimes(1);
    hook.rerender({ isOffline: false });
    network(true);
    expect(reconnect).toHaveBeenCalledTimes(1);
  });
});

describe("online watch", () => {
  it("works offline as soon as the network is lost", () => {
    const { handles } = setup();
    network(true);
    expect(handles.values.offline).toBe(false);
    network(false);
    expect(handles.values.offline).toBe(true);
  });

  it("checks the server when the live connection stays down", async () => {
    const { handles, emit, realtime, me } = setup();
    realtime.isConnected = false;
    emit("disconnect");
    await advance(4999);
    expect(me).not.toHaveBeenCalled();
    await advance(1);
    expect(me).toHaveBeenCalledTimes(1);
    expect(handles.values.offline).toBe(true);
  });

  it("stays online when the connection returns in time or the server answers", async () => {
    const { handles, emit, realtime, me } = setup();
    realtime.isConnected = false;
    emit("disconnect");
    emit("connect");
    await advance(10_000);
    expect(me).not.toHaveBeenCalled();
    me.mockRejectedValueOnce(
      Object.assign(new Error("Forbidden"), { status: 403 }),
    );
    emit("disconnect");
    await advance(5000);
    expect(me).toHaveBeenCalledTimes(1);
    expect(handles.values.offline).toBe(false);
  });

  it("skips the check in the background, while connected or signed out", async () => {
    const { emit, realtime, handles, me } = setup();
    emit("disconnect");
    await advance(5000);
    realtime.isConnected = false;
    Object.defineProperty(AppState, "currentState", {
      value: "background",
      configurable: true,
    });
    emit("disconnect");
    await advance(5000);
    Object.defineProperty(AppState, "currentState", {
      value: "active",
      configurable: true,
    });
    handles.setUser(null);
    emit("disconnect");
    await advance(5000);
    expect(me).not.toHaveBeenCalled();
  });

  it("ignores a lost network of an older sign-in", () => {
    const { handles } = setup();
    handles.generationRef.current += 1;
    network(false);
    expect(handles.values.offline).toBe(false);
  });
});

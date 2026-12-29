import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConnectionError } from "@opencuria/client/connection";

interface NetworkState {
  isConnected?: boolean;
}
const listeners = new Set<(state: NetworkState) => void>();
/** What the system answers when asked for the network. */
const asked = vi.fn<() => Promise<NetworkState>>();
vi.mock("expo-network", () => ({
  addNetworkStateListener: (listener: (state: NetworkState) => void) => {
    listeners.add(listener);
    return { remove: () => listeners.delete(listener) };
  },
  getNetworkStateAsync: () => asked(),
}));

const { isUnreachable, watchNetwork } = await import("./connectivity");
const { moveApp } = await import("../platform/test-mocks/react-native");

/** How long a lost network may come back unnoticed (connectivity.ts). */
const NETWORK_LOSS_GRACE_MS = 2_000;

describe("isUnreachable", () => {
  it("tells missing answers from answers of the server", () => {
    expect(isUnreachable(new ConnectionError())).toBe(true);
    expect(isUnreachable({ status: 0, code: "timeout" })).toBe(true);
    expect(isUnreachable({ status: 503 })).toBe(true);
    expect(isUnreachable({ status: 401 })).toBe(false);
    expect(isUnreachable({ status: 500 })).toBe(false);
  });
});

describe("watchNetwork", () => {
  const changes: boolean[] = [];
  let stop = (): void => undefined;

  beforeEach(() => {
    vi.useFakeTimers();
    listeners.clear();
    changes.length = 0;
    asked.mockResolvedValue({ isConnected: false });
    stop = watchNetwork((connected) => changes.push(connected));
  });
  afterEach(() => {
    stop();
    moveApp("active");
    vi.useRealTimers();
  });

  /** The system reports the network of the app. */
  const emit = (isConnected: boolean) => {
    listeners.forEach((listener) => {
      listener({ isConnected });
    });
  };
  const pass = (ms: number) => vi.advanceTimersByTimeAsync(ms);

  it("reports a returning network at once and a lost one once it lasts", async () => {
    // A handover: lost and back within the grace period.
    emit(false);
    await pass(NETWORK_LOSS_GRACE_MS - 1);
    emit(true);
    await pass(NETWORK_LOSS_GRACE_MS);
    expect(changes).toEqual([true]);

    emit(false);
    await pass(NETWORK_LOSS_GRACE_MS);
    expect(changes).toEqual([true, false]);

    stop();
    emit(true);
    expect(changes).toEqual([true, false]);
    expect(listeners.size).toBe(0);
  });

  it("ignores a network the system takes only while the app is away", async () => {
    moveApp("background");
    emit(false);
    await pass(60_000);
    expect(changes).toEqual([]);
    moveApp("active");
    // The network is back before the system reports it.
    asked.mockResolvedValue({ isConnected: true });
    await pass(NETWORK_LOSS_GRACE_MS);
    expect(changes).toEqual([]);

    moveApp("background");
    emit(false);
    moveApp("active");
    asked.mockResolvedValue({ isConnected: false });
    await pass(NETWORK_LOSS_GRACE_MS);
    expect(changes).toEqual([false]);
  });

  it("believes the report when the system gives no answer", async () => {
    asked.mockRejectedValue(new Error("no permission"));
    emit(false);
    await pass(NETWORK_LOSS_GRACE_MS);
    expect(changes).toEqual([false]);
  });

  it("drops an answer that a newer report or the end overtook", async () => {
    let answer: (state: NetworkState) => void = () => undefined;
    asked.mockImplementation(
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    emit(false);
    await pass(NETWORK_LOSS_GRACE_MS);
    emit(true);
    answer({ isConnected: false });
    await pass(0);
    expect(changes).toEqual([true]);

    emit(false);
    await pass(NETWORK_LOSS_GRACE_MS);
    stop();
    answer({ isConnected: false });
    await pass(0);
    expect(changes).toEqual([true]);
  });
});

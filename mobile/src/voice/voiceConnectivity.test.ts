import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppVoiceConnectivity } from "./voiceConnectivity";

const platform = vi.hoisted(() => ({
  network: null as ((connected: boolean) => void) | null,
  stopNetwork: vi.fn(),
  appState: null as ((state: string) => void) | null,
  removeAppState: vi.fn(),
}));
vi.mock("react-native", () => ({
  AppState: {
    addEventListener: (_event: string, listener: (state: string) => void) => {
      platform.appState = listener;
      return { remove: platform.removeAppState };
    },
  },
}));
vi.mock("../offline/connectivity", () => ({
  watchNetwork: (listener: (connected: boolean) => void) => {
    platform.network = listener;
    return platform.stopNetwork;
  },
}));

function setNetwork(connected: boolean) {
  platform.network?.(connected);
}
function setAppState(state: string) {
  platform.appState?.(state);
}

beforeEach(() => {
  vi.clearAllMocks();
  platform.network = null;
  platform.appState = null;
});

describe("AppVoiceConnectivity", () => {
  it("is online with a network and a reachable server", () => {
    const connectivity = new AppVoiceConnectivity();
    expect(connectivity.online()).toBe(true);
    setNetwork(false);
    expect(connectivity.online()).toBe(false);
    setNetwork(true);
    connectivity.setServerReachable(false);
    expect(connectivity.online()).toBe(false);
  });

  it("tells its listeners only when being online changes", () => {
    const connectivity = new AppVoiceConnectivity();
    const heard: boolean[] = [];
    connectivity.watch((online) => heard.push(online));
    setNetwork(true);
    setNetwork(false);
    // Still offline: the server's state does not matter now.
    connectivity.setServerReachable(false);
    setNetwork(true);
    connectivity.setServerReachable(true);
    expect(heard).toEqual([false, true]);
  });

  it("wakes its listeners when the app returns to the foreground online", () => {
    const connectivity = new AppVoiceConnectivity();
    const heard: boolean[] = [];
    connectivity.watch((online) => heard.push(online));
    setAppState("background");
    setAppState("active");
    expect(heard).toEqual([true]);
    setNetwork(false);
    setAppState("active");
    expect(heard).toEqual([true, false]);
  });

  it("stops telling a listener that unsubscribed", () => {
    const connectivity = new AppVoiceConnectivity();
    const listener = vi.fn();
    const stop = connectivity.watch(listener);
    stop();
    setNetwork(false);
    expect(listener).not.toHaveBeenCalled();
  });

  it("stops watching the platform and its listeners when disposed", () => {
    const connectivity = new AppVoiceConnectivity();
    const listener = vi.fn();
    connectivity.watch(listener);
    platform.stopNetwork.mockImplementationOnce(() => {
      throw new Error("Already gone");
    });
    expect(() => {
      connectivity.dispose();
    }).not.toThrow();
    expect(platform.stopNetwork).toHaveBeenCalledTimes(1);
    expect(platform.removeAppState).toHaveBeenCalledTimes(1);
    connectivity.setServerReachable(false);
    expect(listener).not.toHaveBeenCalled();
    // A second dispose has nothing left to stop.
    connectivity.dispose();
    expect(platform.stopNetwork).toHaveBeenCalledTimes(1);
  });
});

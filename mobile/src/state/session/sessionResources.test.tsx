import { act, renderHook } from "@testing-library/react-native";
import { StrictMode } from "react";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { mockClient } from "../../settings/testUtils";
import { sessionHandles } from "./session.fixtures";
import { useSessionResources } from "./sessionResources";

function signedInHandles() {
  const handles = sessionHandles();
  const dispose = jest.fn();
  const client: OpenCuriaClient = mockClient({ realtime: { dispose } });
  handles.clientRef.current = client;
  handles.values.client = client;
  return { handles, client, dispose };
}

async function flushMicrotasks() {
  await act(async () => {
    await Promise.resolve();
  });
}

describe("useSessionResources", () => {
  it("disposes every resource and the client with the scope, even when one throws", () => {
    const { handles, dispose } = signedInHandles();
    const { result } = renderHook(() => useSessionResources(handles));
    const first = jest.fn(() => {
      throw new Error("already gone");
    });
    const second = jest.fn();
    result.current.registerResource(first);
    result.current.registerResource(second);
    act(() => {
      result.current.disposeScope();
    });
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(1);
    expect(dispose).toHaveBeenCalledTimes(1);
    expect(handles.clientRef.current).toBeNull();
    expect(handles.values.client).toBeNull();
    act(() => {
      result.current.disposeScope();
    });
    expect(second).toHaveBeenCalledTimes(1);
  });

  it("keeps the client state when asked and lets a resource unregister", () => {
    const { handles } = signedInHandles();
    const { result } = renderHook(() => useSessionResources(handles));
    const dispose = jest.fn();
    const unregister = result.current.registerResource(dispose);
    unregister();
    act(() => {
      result.current.disposeScope(false);
    });
    expect(dispose).not.toHaveBeenCalled();
    expect(handles.values.client).not.toBeNull();
  });

  it("disposes a resource at once when no sign-in is there to own it", () => {
    const handles = sessionHandles();
    const { result } = renderHook(() => useSessionResources(handles));
    const dispose = jest.fn();
    result.current.registerResource(dispose)();
    expect(dispose).toHaveBeenCalledTimes(1);
  });

  it("runs the sign-out cleanups in order and reports the first failure", async () => {
    const handles = sessionHandles();
    const { result } = renderHook(() => useSessionResources(handles));
    const calls: string[] = [];
    const cleanup = (name: string) => ({
      run: () => {
        calls.push(name);
        return Promise.resolve();
      },
      undo: () => {
        calls.push(`${name} undone`);
      },
    });
    result.current.registerSignOutCleanup(cleanup("push"));
    const stopLive = result.current.registerSignOutCleanup(cleanup("live"));
    expect(await result.current.revokeDevices()).toBe(true);
    result.current.restoreDevices();
    stopLive();
    result.current.registerSignOutCleanup({
      run: () => Promise.reject(new Error("Push proxy unreachable")),
      undo: jest.fn(),
    });
    expect(await result.current.revokeDevices()).toBe(false);
    expect(calls).toEqual([
      "push",
      "live",
      "push undone",
      "live undone",
      "push",
    ]);
    expect(handles.values.error).toBe("Push proxy unreachable");
  });

  it("clears the foreground refreshes and cleanups with the scope", async () => {
    const { handles } = signedInHandles();
    const { result } = renderHook(() => useSessionResources(handles));
    const refresh = jest.fn();
    const cleanup = jest.fn(() => Promise.resolve());
    result.current.registerSignOutCleanup({ run: cleanup, undo: jest.fn() });
    const stop = result.current.registerForegroundRefresh(refresh);
    expect([...result.current.foregroundRefreshersRef.current]).toEqual([
      refresh,
    ]);
    stop();
    expect(result.current.foregroundRefreshersRef.current.size).toBe(0);
    result.current.registerForegroundRefresh(refresh);
    act(() => {
      result.current.disposeScope();
    });
    expect(result.current.foregroundRefreshersRef.current.size).toBe(0);
    await result.current.revokeDevices();
    expect(cleanup).not.toHaveBeenCalled();
  });

  it("ends the sign-in's work when the provider unmounts for good", async () => {
    const { handles, client, dispose } = signedInHandles();
    handles.generationRef.current = 3;
    const { unmount } = renderHook(() => useSessionResources(handles));
    unmount();
    await flushMicrotasks();
    expect(handles.generationRef.current).toBe(4);
    expect(dispose).toHaveBeenCalledTimes(1);
    expect(handles.clientRef.current).toBeNull();
    expect(handles.values.client).toBe(client);
  });

  it("keeps the scope through React's development double mount", async () => {
    const { handles, client, dispose } = signedInHandles();
    handles.generationRef.current = 3;
    renderHook(() => useSessionResources(handles), { wrapper: StrictMode });
    await flushMicrotasks();
    expect(handles.generationRef.current).toBe(3);
    expect(dispose).not.toHaveBeenCalled();
    expect(handles.clientRef.current).toBe(client);
  });
});

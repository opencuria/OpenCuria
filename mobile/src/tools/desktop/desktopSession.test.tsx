import { AppState, type AppStateStatus } from "react-native";
import { act, renderHook } from "@testing-library/react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { ConnectionError } from "@opencuria/client/connection";
import { useDesktopViewer } from "./desktopSession";
import { fakeClient } from "./desktopClient.fixtures";

jest.mock("expo-crypto", () => ({
  randomUUID: () => "11111111-2222-4333-8444-555555555555",
}));

const VIEWER = "11111111-2222-4333-8444-555555555555";
/** Longer than a desktop may take to start. */
const STARTUP_EXPIRED_MS = 31_000;

async function flush() {
  for (let index = 0; index < 6; index += 1)
    await act(async () => {
      await Promise.resolve();
    });
}

function renderViewer(client: OpenCuriaClient, active = true) {
  return renderHook(
    ({ on }: { on: boolean }) => useDesktopViewer(client, "ws", on),
    { initialProps: { on: active } },
  );
}

const computerUse = (subtask: string, workspace = "ws") => ({
  workspace_id: workspace,
  session_id: "s",
  subtask_id: subtask,
  agent: "ComputerUse",
});

beforeEach(() => {
  jest.useFakeTimers({
    doNotFake: ["queueMicrotask", "nextTick", "setImmediate"],
  });
});
afterEach(() => {
  jest.clearAllTimers();
  jest.useRealTimers();
});

describe("useDesktopViewer", () => {
  it("starts the desktop only once the panel is shown and shares one viewer per client", async () => {
    const fake = fakeClient();
    const { result, rerender } = renderViewer(fake.client, false);
    await flush();
    expect(fake.desktop.start).not.toHaveBeenCalled();
    rerender({ on: true });
    await flush();
    expect(fake.desktop.start).toHaveBeenCalledWith(
      "ws",
      expect.objectContaining({
        viewer_client_id: VIEWER,
      }),
      expect.anything(),
    );
    expect(result.current.snapshot.wanted).toBe(true);
    const other = renderViewer(fake.client);
    expect(other.result.current.coordinator).toBe(result.current.coordinator);
  });

  it("follows Computer Use runs of this workspace only", async () => {
    const fake = fakeClient();
    const { result } = renderViewer(fake.client);
    await flush();
    expect(result.current.computerUseActive).toBe(false);
    act(() => {
      fake.emit("harness.subtask_started", computerUse("run-1", "other"));
      fake.emit("harness.subtask_started", {
        ...computerUse("run-x"),
        agent: "explore",
      });
    });
    expect(result.current.computerUseActive).toBe(false);
    act(() => {
      fake.emit("harness.subtask_started", computerUse("run-1"));
      fake.emit("harness.subtask_started", computerUse("run-2"));
    });
    expect(result.current.computerUseActive).toBe(true);
    act(() => {
      fake.emit("harness.subtask_finished", computerUse("run-1"));
    });
    expect(result.current.computerUseActive).toBe(true);
    act(() => {
      fake.emit("harness.subtask_finished", computerUse("run-2"));
    });
    expect(result.current.computerUseActive).toBe(false);
  });

  it("takes control for this viewer while agents wait, and gives it back", async () => {
    const fake = fakeClient();
    const { result } = renderViewer(fake.client);
    await flush();
    act(() => {
      fake.emit("harness.subtask_started", computerUse("run-1"));
    });
    await act(() => result.current.takeControl());
    expect(fake.desktop.takeControl).toHaveBeenCalledWith("ws", VIEWER);
    expect(result.current).toMatchObject({
      ownControl: true,
      userControl: true,
      // Computer Use waits; it is not stopped.
      computerUseActive: true,
      controlBusy: false,
    });
    await act(() => result.current.releaseControl());
    expect(fake.desktop.releaseControl).toHaveBeenCalledWith("ws", VIEWER);
    expect(result.current.ownControl).toBe(false);
    expect(result.current.userControl).toBe(false);
  });

  it("keeps watching when taking control fails", async () => {
    const fake = fakeClient();
    const { result } = renderViewer(fake.client);
    await flush();
    fake.desktop.takeControl.mockRejectedValueOnce(new Error("Busy"));
    await act(async () => {
      await expect(result.current.takeControl()).rejects.toThrow("Busy");
    });
    expect(result.current.ownControl).toBe(false);
    expect(result.current.controlBusy).toBe(false);
  });

  it("follows control taken or given back on this workspace", async () => {
    const fake = fakeClient();
    const { result } = renderViewer(fake.client);
    await flush();
    const statuses = () => fake.desktop.status.mock.calls.length;
    const before = statuses();
    act(() => {
      fake.emit("desktop:control", {
        workspace_id: "other",
        user_control: true,
      });
    });
    expect(result.current.userControl).toBe(false);
    // Someone else's viewer took it: this one does not hold it.
    void fake.setControl({ user_control: true, own_control: false });
    act(() => {
      fake.emit("desktop:control", { workspace_id: "ws", user_control: true });
    });
    expect(result.current.userControl).toBe(true);
    expect(result.current.ownControl).toBe(false);
    await flush();
    expect(statuses()).toBeGreaterThan(before);
    expect(result.current.userControl).toBe(true);
    void fake.setControl({ user_control: false, own_control: false });
    act(() => {
      fake.emit("desktop:control", { workspace_id: "ws", user_control: false });
    });
    expect(result.current.userControl).toBe(false);
    await flush();
  });

  it("refreshes on desktop events of this workspace and returning to the app", async () => {
    const fake = fakeClient();
    let appState: ((state: AppStateStatus) => void) | null = null;
    jest
      .spyOn(AppState, "addEventListener")
      .mockImplementation((_type, listener) => {
        appState = listener;
        return { remove: jest.fn() };
      });
    renderViewer(fake.client);
    await flush();
    const statuses = () => fake.desktop.status.mock.calls.length;
    const before = statuses();
    act(() => {
      fake.emit("desktop:started", { workspace_id: "other" });
    });
    await flush();
    expect(statuses()).toBe(before);
    act(() => {
      fake.emit("desktop:stopped", { workspace_id: "ws" });
    });
    await flush();
    expect(statuses()).toBeGreaterThan(before);
    const renewals = fake.desktop.renew.mock.calls.length;
    act(() => {
      appState?.("active");
    });
    await flush();
    expect(fake.desktop.renew.mock.calls.length).toBeGreaterThan(renewals);
  });

  it("starts the desktop once more when the app returns after a start without an answer", async () => {
    const fake = fakeClient();
    const away = new ConnectionError();
    fake.desktop.start.mockRejectedValueOnce(away);
    fake.desktop.status.mockRejectedValue(away);
    let appState: ((state: AppStateStatus) => void) | null = null;
    jest
      .spyOn(AppState, "addEventListener")
      .mockImplementation((_type, listener) => {
        appState = listener;
        return { remove: jest.fn() };
      });
    const { result } = renderViewer(fake.client);
    await flush();
    await act(() => jest.advanceTimersByTimeAsync(STARTUP_EXPIRED_MS));
    expect(result.current.snapshot.startupFailed).toBe(true);

    fake.desktop.status.mockImplementation(fake.desktop.renew);
    act(() => {
      appState?.("active");
    });
    await flush();
    expect(fake.desktop.start).toHaveBeenCalledTimes(2);
    expect(result.current.snapshot.startupFailed).toBe(false);
  });

  it("releases its workspace subscription and listeners when unmounted", async () => {
    const fake = fakeClient();
    const { unmount } = renderViewer(fake.client);
    await flush();
    expect(fake.realtime.subscribeWorkspace).toHaveBeenCalledWith("ws");
    unmount();
    const before = fake.desktop.status.mock.calls.length;
    act(() => {
      fake.emit("desktop:started", { workspace_id: "ws" });
    });
    await flush();
    expect(fake.desktop.status.mock.calls.length).toBe(before);
  });
});

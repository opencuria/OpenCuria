import { act, renderHook } from "@testing-library/react-native";
import { usePolling } from "./usePolling";

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

async function advance(ms: number) {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(ms);
  });
}

describe("usePolling", () => {
  it("polls every interval with the latest callback", async () => {
    const first = jest.fn();
    const second = jest.fn();
    const hook = renderHook(
      ({ poll }: { poll: () => unknown }) => {
        usePolling(poll, 1000);
      },
      { initialProps: { poll: first } },
    );
    await advance(999);
    expect(first).not.toHaveBeenCalled();
    await advance(1);
    expect(first).toHaveBeenCalledTimes(1);
    hook.rerender({ poll: second });
    await advance(2000);
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(2);
  });

  it("waits for a slow poll before the next interval starts", async () => {
    let finish: () => void = () => undefined;
    const poll = jest.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    renderHook(() => {
      usePolling(poll, 1000);
    });
    await advance(1000);
    await advance(5000);
    expect(poll).toHaveBeenCalledTimes(1);
    await act(async () => {
      finish();
      await Promise.resolve();
    });
    await advance(1000);
    expect(poll).toHaveBeenCalledTimes(2);
  });

  it("keeps polling after a failed poll", async () => {
    const poll = jest.fn(() => Promise.reject(new Error("offline")));
    renderHook(() => {
      usePolling(poll, 500);
    });
    await advance(1500);
    expect(poll).toHaveBeenCalledTimes(3);
  });

  it("does not poll while disabled and stops once the page is gone", async () => {
    const poll = jest.fn();
    const hook = renderHook(
      ({ enabled }: { enabled: boolean }) => {
        usePolling(poll, 1000, enabled);
      },
      { initialProps: { enabled: false } },
    );
    await advance(3000);
    expect(poll).not.toHaveBeenCalled();
    hook.rerender({ enabled: true });
    await advance(1000);
    expect(poll).toHaveBeenCalledTimes(1);
    hook.unmount();
    await advance(5000);
    expect(poll).toHaveBeenCalledTimes(1);
  });

  it("schedules nothing after the page left during a running poll", async () => {
    let finish: () => void = () => undefined;
    const poll = jest.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    const hook = renderHook(() => {
      usePolling(poll, 1000);
    });
    await advance(1000);
    hook.unmount();
    await act(async () => {
      finish();
      await Promise.resolve();
    });
    await advance(5000);
    expect(poll).toHaveBeenCalledTimes(1);
  });
});

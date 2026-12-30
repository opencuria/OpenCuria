import { act, renderHook } from "@testing-library/react-native";
import { useNow } from "./useNow";

const NOW = new Date(2026, 10, 3, 12);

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

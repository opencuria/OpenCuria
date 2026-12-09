import { act, renderHook } from "@testing-library/react-native";
import { AppState, type AppStateStatus } from "react-native";
import { useSavedChatCleanup } from "./useSavedChatCleanup";

/** Delay of the first clean-up after opening (useSavedChatCleanup.ts). */
const CLEANUP_DELAY_MS = 5_000;

/** Least time between later clean-ups (useSavedChatCleanup.ts). */
const CLEANUP_INTERVAL_MS = 6 * 60 * 60 * 1000;

const SCOPE = "https://curia.test/api/v1|org|7";

describe("useSavedChatCleanup", () => {
  let changes: ((state: AppStateStatus) => void)[];
  const remove = jest.fn();

  beforeEach(() => {
    jest.useFakeTimers();
    changes = [];
    jest
      .spyOn(AppState, "addEventListener")
      .mockImplementation((_event, listener) => {
        changes.push(listener);
        return { remove };
      });
  });

  afterEach(() => {
    jest.useRealTimers();
    jest.restoreAllMocks();
  });

  function returnToApp() {
    act(() => {
      for (const change of changes) change("active");
    });
  }

  it("deletes expired chats shortly after opening and on later returns", () => {
    const cleanUp = jest.fn<Promise<void>, [string | null]>(() =>
      Promise.resolve(),
    );
    const { unmount } = renderHook(() => {
      useSavedChatCleanup(SCOPE, { cleanUp });
    });

    expect(cleanUp).not.toHaveBeenCalled();
    act(() => {
      jest.advanceTimersByTime(CLEANUP_DELAY_MS);
    });
    expect(cleanUp).toHaveBeenCalledWith(SCOPE);

    // Coming back soon does not clean up again; hours later it does.
    returnToApp();
    expect(cleanUp).toHaveBeenCalledTimes(1);
    act(() => {
      jest.setSystemTime(Date.now() + CLEANUP_INTERVAL_MS);
    });
    returnToApp();
    expect(cleanUp).toHaveBeenCalledTimes(2);

    unmount();
    expect(remove).toHaveBeenCalled();
  });

  it("waits for an account", () => {
    const cleanUp = jest.fn<Promise<void>, [string | null]>(() =>
      Promise.resolve(),
    );
    renderHook(() => {
      useSavedChatCleanup(null, { cleanUp });
    });
    act(() => {
      jest.advanceTimersByTime(CLEANUP_DELAY_MS);
    });
    expect(cleanUp).not.toHaveBeenCalled();
  });
});

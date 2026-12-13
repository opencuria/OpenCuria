import { act, renderHook } from "@testing-library/react-native";
import { AppState, type AppStateStatus } from "react-native";
import { useForegroundReload } from "./useForegroundReload";

describe("useForegroundReload", () => {
  const listeners = new Set<(state: AppStateStatus) => void>();

  beforeEach(() => {
    listeners.clear();
    jest
      .spyOn(AppState, "addEventListener")
      .mockImplementation((_, listener) => {
        listeners.add(listener);
        return {
          remove: () => {
            listeners.delete(listener);
          },
        };
      });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  function enter(state: AppStateStatus) {
    act(() => {
      for (const listener of listeners) listener(state);
    });
  }

  it("reloads with the latest callback when the app returns to the foreground", () => {
    const first = jest.fn();
    const second = jest.fn();
    const hook = renderHook(
      ({ reload }: { reload: () => unknown }) => {
        useForegroundReload(reload);
      },
      { initialProps: { reload: first } },
    );
    hook.rerender({ reload: second });
    enter("active");
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
    expect(listeners.size).toBe(1);
  });

  it("does not reload while the app goes to the background", () => {
    const reload = jest.fn();
    renderHook(() => {
      useForegroundReload(reload);
    });
    enter("background");
    enter("inactive");
    expect(reload).not.toHaveBeenCalled();
  });

  it("stops listening once the page is gone", () => {
    const reload = jest.fn();
    const hook = renderHook(() => {
      useForegroundReload(reload);
    });
    hook.unmount();
    expect(listeners.size).toBe(0);
    enter("active");
    expect(reload).not.toHaveBeenCalled();
  });
});

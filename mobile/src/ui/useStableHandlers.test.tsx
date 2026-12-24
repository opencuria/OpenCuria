import { renderHook } from "@testing-library/react-native";
import { useStableHandlers } from "./useStableHandlers";

interface Handlers {
  onOpen: ((id: string) => void) | undefined;
  onClose: (() => void) | undefined;
}

const stable = (initialProps: Handlers) =>
  renderHook(
    ({ onOpen, onClose }: Handlers) => useStableHandlers({ onOpen, onClose }),
    { initialProps },
  );

describe("useStableHandlers", () => {
  it("keeps its handlers between renders and calls the latest ones", () => {
    const first = { onOpen: jest.fn(), onClose: jest.fn() };
    const second = { onOpen: jest.fn(), onClose: jest.fn() };
    const { result, rerender } = stable(first);
    const handlers = result.current;
    handlers.onOpen?.("a");
    rerender(second);
    expect(result.current).toBe(handlers);
    handlers.onOpen?.("b");
    handlers.onClose?.();
    expect(first.onOpen.mock.calls).toEqual([["a"]]);
    expect(first.onClose).not.toHaveBeenCalled();
    expect(second.onOpen.mock.calls).toEqual([["b"]]);
    expect(second.onClose).toHaveBeenCalledTimes(1);
  });

  it("has no handler where the host has none", () => {
    const onOpen = jest.fn();
    const { result, rerender } = stable({ onOpen, onClose: undefined });
    const { onOpen: open } = result.current;
    expect(result.current.onClose).toBeUndefined();
    rerender({ onOpen: undefined, onClose: jest.fn() });
    expect(result.current.onOpen).toBeUndefined();
    expect(result.current.onClose).toBeInstanceOf(Function);
    // A press that was on its way reaches nothing any more.
    open?.("late");
    expect(onOpen).not.toHaveBeenCalled();
  });
});

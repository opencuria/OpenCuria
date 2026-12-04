import { renderHook } from "@testing-library/react-native";
import { useLatest } from "./useLatest";

describe("useLatest", () => {
  it("returns one stable getter of the latest render's value", () => {
    const hook = renderHook(
      ({ value }: { value: string }) => useLatest(value),
      { initialProps: { value: "first" } },
    );
    const latest = hook.result.current;
    expect(latest()).toBe("first");
    hook.rerender({ value: "second" });
    expect(hook.result.current).toBe(latest);
    expect(latest()).toBe("second");
  });
});

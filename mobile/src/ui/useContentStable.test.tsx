import { renderHook } from "@testing-library/react-native";
import { useContentStable } from "./useContentStable";

describe("useContentStable", () => {
  it("keeps the first copy while the content stays the same", () => {
    const first = ["a", "b"];
    const hook = renderHook(
      ({ value }: { value: string[] }) => useContentStable(value),
      { initialProps: { value: first } },
    );
    hook.rerender({ value: ["a", "b"] });
    expect(hook.result.current).toBe(first);
    const next = ["a", "c"];
    hook.rerender({ value: next });
    expect(hook.result.current).toBe(next);
  });
});

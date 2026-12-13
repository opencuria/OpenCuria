import { renderHook } from "@testing-library/react-native";
import { useNativeTextSync } from "./useNativeTextSync";

function setup(initial: string) {
  const text = { set: jest.fn<undefined, [string]>() };
  const onChange = jest.fn<undefined, [string]>();
  const hook = renderHook(
    ({ value }: { value: string }) => useNativeTextSync(text, value, onChange),
    { initialProps: { value: initial } },
  );
  return { text, onChange, hook };
}

describe("useNativeTextSync", () => {
  it("writes a value set from outside into the native text", () => {
    const { text, hook } = setup("draft");
    expect(text.set).not.toHaveBeenCalled();
    hook.rerender({ value: "" });
    expect(text.set).toHaveBeenCalledWith("");
  });

  it("reports the user's edits without writing them back", () => {
    const { text, onChange, hook } = setup("");
    hook.result.current("hello");
    expect(onChange).toHaveBeenCalledWith("hello");
    hook.rerender({ value: "hello" });
    expect(text.set).not.toHaveBeenCalled();
  });
});

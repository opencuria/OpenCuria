import { act, renderHook } from "@testing-library/react-native";
import type { ChatControllerSnapshot, ChatSource } from "./chatSnapshot";
import { chatSource } from "./chatSource.fixtures";
import { useChatPart } from "./useChatPart";

const busyOf = (chat: ChatControllerSnapshot) => chat.busy;
const errorOf = ({ error }: ChatControllerSnapshot) => ({ error });
const sameError = (left: { error: unknown }, right: { error: unknown }) =>
  left.error === right.error;

describe("useChatPart", () => {
  it("renders again only when its part of the chat changes", () => {
    const source = chatSource();
    let renders = 0;
    const hook = renderHook(() => {
      renders += 1;
      return useChatPart(source, busyOf);
    });
    act(() => {
      source.publish({ messages: [], error: "Turn failed." });
    });
    expect(hook.result.current).toBe(false);
    expect(renders).toBe(1);
    act(() => {
      source.publish({ busy: true });
    });
    expect(hook.result.current).toBe(true);
    expect(renders).toBe(2);
  });

  it("keeps a part that is the same and reads another source at once", () => {
    const first = chatSource({ error: "Gone." });
    const hook = renderHook(
      ({ source }: { source: ChatSource }) =>
        useChatPart(source, errorOf, sameError),
      { initialProps: { source: first } },
    );
    const part = hook.result.current;
    act(() => {
      first.publish({ busy: true });
    });
    expect(hook.result.current).toBe(part);
    act(() => {
      first.publish({ error: null });
    });
    expect(hook.result.current).toEqual({ error: null });

    hook.rerender({ source: chatSource({ error: "Other." }) });
    expect(hook.result.current).toEqual({ error: "Other." });
    act(() => {
      first.publish({ error: "Late." });
    });
    expect(hook.result.current).toEqual({ error: "Other." });
  });
});

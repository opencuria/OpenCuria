import React, { useRef } from "react";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
} from "@testing-library/react-native";
import { makeMutable } from "react-native-reanimated";
import { ScrollView, View, type ScrollViewProps } from "react-native";
import { KeyboardAwareLegendList } from "@legendapp/list/keyboard";
import type { LegendListRef } from "@legendapp/list/react-native";
import type { HarnessMessage, HarnessPart } from "@opencuria/chat-core/harness";
import type { LegendListControl } from "../../ui/testing.fixtures";
import {
  useLatestHandler,
  useListReady,
  useOrderedMessages,
  usePromptSelection,
  useTodoAnchor,
  useTranscriptEnd,
  useVisibleMessages,
} from "./transcriptState";

type Fixtures = typeof import("../../ui/testing.fixtures");

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const mockList: LegendListControl = {
  scrollToEnd: jest.fn(() => Promise.resolve()),
  nearEnd: { current: true },
  nearEndListeners: new Set(),
  atEnd: { current: true, distance: 0, listeners: new Set() },
};
jest.mock("@legendapp/list/keyboard", () =>
  jest
    .requireActual<Fixtures>("../../ui/testing.fixtures")
    .keyboardLegendList(() => mockList),
);
const mockRegisterScrollToEnd = jest.fn<() => void, [() => Promise<void>]>(
  () => () => undefined,
);
jest.mock("../ChatLayout", () => ({
  useChatLayout: () => ({ registerScrollToEnd: mockRegisterScrollToEnd }),
}));

const message = (
  id: string,
  position: number | undefined,
  parts: HarnessPart[] = [],
  role: HarnessMessage["role"] = "assistant",
): HarnessMessage => ({
  id,
  session_id: "s1",
  role,
  content: "",
  parts,
  ...(position === undefined ? {} : { position }),
});
const todoCall = (id: string): HarnessPart => ({
  id,
  session_id: "s1",
  type: "tool",
  tool: "todowrite",
  title: "",
  state: "completed",
  output: "",
});

/** Hooks that need the list's ref, run beside the (mocked) list. */
function withList<Result>(
  use: (listRef: React.RefObject<LegendListRef | null>) => Result,
) {
  const result: { current: Result | null } = { current: null };
  function Harness({ messages }: { messages: HarnessMessage[] }) {
    const listRef = useRef<LegendListRef>(null);
    result.current = use(listRef);
    return (
      <KeyboardAwareLegendList
        ref={listRef}
        data={messages}
        renderItem={() => null}
      />
    );
  }
  const view = render(<Harness messages={[message("m1", 0)]} />);
  const current = () => {
    if (!result.current) throw new Error("The harness did not render.");
    return result.current;
  };
  return { view, current, Harness };
}

/** What the list reports of its rows on screen. */
function viewable(items: [HarnessMessage, boolean][]) {
  const viewableItems = items.map(([item, isViewable], index) => ({
    item,
    isViewable,
    key: item.id,
    index,
    containerId: index,
  }));
  return {
    viewableItems,
    changed: [],
    start: 0,
    end: items.length - 1,
    startBuffered: 0,
    endBuffered: items.length - 1,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockList.nearEnd.current = true;
  mockList.nearEndListeners.clear();
  mockList.atEnd = { current: true, distance: 0, listeners: new Set() };
});

describe("useVisibleMessages", () => {
  it("keeps the viewable rows and the same set while they stay the same", () => {
    const { result } = renderHook(() => useVisibleMessages());
    const report = (items: [HarnessMessage, boolean][]) => {
      act(() => {
        result.current.onViewableItemsChanged(viewable(items));
      });
    };
    report([
      [message("a", 0), true],
      [message("b", 1), false],
    ]);
    const first = result.current.visible;
    expect([...first]).toEqual(["a"]);
    report([[message("a", 0), true]]);
    expect(result.current.visible).toBe(first);
    report([[message("b", 1), true]]);
    expect([...result.current.visible]).toEqual(["b"]);
  });
});

describe("useOrderedMessages", () => {
  it("orders by position with live replies last and hides what an edit replaces", () => {
    jest.useFakeTimers();
    const messages = [
      message("live", undefined),
      message("b", 1),
      message("a", 0),
    ];
    const hook = withList((listRef) => ({
      all: useOrderedMessages(messages, null, listRef),
      edited: useOrderedMessages(messages, "a", listRef),
      missing: useOrderedMessages(messages, "gone", listRef),
    }));
    expect(hook.current().all.map(({ id }) => id)).toEqual(["a", "b", "live"]);
    expect(hook.current().edited.map(({ id }) => id)).toEqual(["a"]);
    expect(hook.current().missing.map(({ id }) => id)).toEqual([
      "a",
      "b",
      "live",
    ]);
    // The prompt being edited scrolls to the end (once per editing hook).
    act(() => {
      jest.runOnlyPendingTimers();
    });
    expect(mockList.scrollToEnd).toHaveBeenCalledTimes(2);
    jest.useRealTimers();
  });
});

describe("useTranscriptEnd", () => {
  const pullScroll = {
    onScroll: jest.fn(),
    onScrollBeginDrag: jest.fn(),
    onScrollEndDrag: jest.fn(),
    onMomentumScrollBegin: jest.fn(),
    onMomentumScrollEnd: jest.fn(),
  };
  /** A scroll of the transcript to `offset` (2000 points of content in 800). */
  function scrollTo(handler: ScrollViewProps["onScroll"], offset: number) {
    render(<ScrollView testID="scrolled" onScroll={handler} />);
    fireEvent.scroll(screen.getByTestId("scrolled"), {
      nativeEvent: {
        contentOffset: { x: 0, y: offset },
        contentSize: { width: 400, height: 2_000 },
        layoutMeasurement: { width: 400, height: 800 },
        contentInset: { top: 0, left: 0, bottom: 0, right: 0 },
      },
    });
    screen.unmount();
  }

  function transcriptEnd(hasMessages = true) {
    const pullState = {
      atEnd: makeMutable(false),
      lastScrollAt: makeMutable(0),
    };
    const hook = withList((listRef) =>
      useTranscriptEnd({ listRef, hasMessages, pullState, pullScroll }),
    );
    return { ...hook, pullState };
  }

  it("offers the jump to the latest message away from the end", () => {
    mockList.nearEnd.current = false;
    const { current } = transcriptEnd();
    expect(current().showJumpToLatest).toBe(true);
    act(() => {
      current().jumpToLatest();
    });
    expect(current().showJumpToLatest).toBe(false);
    expect(mockList.scrollToEnd).toHaveBeenCalledWith({ animated: true });
    act(() => {
      for (const listener of mockList.nearEndListeners) listener(false);
    });
    expect(current().showJumpToLatest).toBe(true);
    act(() => {
      for (const listener of mockList.nearEndListeners) listener(true);
    });
    expect(current().showJumpToLatest).toBe(false);
  });

  it("arms the pull at the end, with a little slack", () => {
    const end = mockList.atEnd ?? {
      current: false,
      distance: 0,
      listeners: new Set(),
    };
    end.current = false;
    end.distance = 20;
    const { pullState } = transcriptEnd();
    expect(pullState.atEnd.get()).toBe(true);
    end.distance = 30;
    act(() => {
      for (const listener of end.listeners) listener(false);
    });
    expect(pullState.atEnd.get()).toBe(false);
  });

  it("tracks the end while the reader scrolls and forwards the scroll", () => {
    const end = mockList.atEnd ?? {
      current: false,
      distance: 0,
      listeners: new Set(),
    };
    end.current = false;
    const { current, pullState } = transcriptEnd();
    scrollTo(current().scrollHandlers.onScroll, 1_190);
    expect(pullState.atEnd.get()).toBe(true);
    scrollTo(current().scrollHandlers.onScroll, 1_000);
    expect(pullState.atEnd.get()).toBe(false);
    expect(pullScroll.onScroll).toHaveBeenCalledTimes(2);
    expect(current().scrollHandlers.onScrollEndDrag).toBe(
      pullScroll.onScrollEndDrag,
    );
  });

  it("rests at the end without messages", () => {
    mockList.nearEnd.current = false;
    const { current, pullState } = transcriptEnd(false);
    expect(current().showJumpToLatest).toBe(false);
    expect(pullState.atEnd.get()).toBe(true);
    expect(mockList.nearEndListeners.size).toBe(0);
  });

  it("lets the chat layout scroll the transcript to its end", async () => {
    transcriptEnd();
    const [[scroll] = []] = mockRegisterScrollToEnd.mock.calls;
    await scroll?.();
    expect(mockList.scrollToEnd).toHaveBeenCalledWith({ animated: true });
  });
});

describe("useTodoAnchor", () => {
  it("anchors the to-do list at the latest call, only while there are to-dos", () => {
    const ordered = [message("m1", 0, [todoCall("t1")]), message("m2", 1)];
    const todos = [
      {
        id: "1",
        content: "Ship",
        status: "pending" as const,
        priority: "high",
        order: 0,
      },
    ];
    expect(
      renderHook(() => useTodoAnchor(ordered, todos)).result.current,
    ).toEqual({
      todoMessageId: "m1",
      todoPartId: "t1",
    });
    expect(renderHook(() => useTodoAnchor(ordered, [])).result.current).toEqual(
      {
        todoMessageId: null,
        todoPartId: null,
      },
    );
  });
});

describe("usePromptSelection", () => {
  it("tells the listening prompt where the transcript was touched", () => {
    const { result } = renderHook(() => usePromptSelection());
    const touch = (pageX: number, pageY: number) => {
      render(
        <View
          testID="transcript"
          onTouchStart={result.current.touchTranscript}
        />,
      );
      fireEvent(screen.getByTestId("transcript"), "touchStart", {
        nativeEvent: { pageX, pageY },
      });
    };
    const first = jest.fn();
    const second = jest.fn();
    const stopFirst = result.current.promptSelection.listen(first);
    const stopSecond = result.current.promptSelection.listen(second);
    // A stale stop does not end the newer listener.
    stopFirst();
    touch(10, 20);
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledWith(10, 20);
    stopSecond();
    touch(1, 2);
    expect(second).toHaveBeenCalledTimes(1);
  });
});

describe("useListReady", () => {
  it("hides the rows until the list is ready, again after it emptied", () => {
    const hook = renderHook(({ has }: { has: boolean }) => useListReady(has), {
      initialProps: { has: true },
    });
    expect(hook.result.current.listReady).toBe(false);
    act(() => {
      hook.result.current.onListReady();
    });
    expect(hook.result.current.listReady).toBe(true);
    hook.rerender({ has: false });
    expect(hook.result.current.listReady).toBe(false);
  });
});

describe("useLatestHandler", () => {
  it("calls the latest handler through a stable callback", () => {
    const hook = renderHook(
      ({ handler }: { handler: ((value: number) => string) | undefined }) =>
        useLatestHandler(handler, "absent"),
      {
        initialProps: { handler: (value: number) => `first ${String(value)}` },
      },
    );
    const stable = hook.result.current;
    hook.rerender({ handler: (value: number) => `second ${String(value)}` });
    expect(hook.result.current).toBe(stable);
    expect(stable?.(1)).toBe("second 1");
    hook.rerender({ handler: undefined });
    expect(hook.result.current).toBeUndefined();
    expect(stable?.(1)).toBe("absent");
  });
});

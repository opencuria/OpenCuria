import React, { createRef } from "react";
import { Animated, Text, View } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import type { LegendListRef } from "@legendapp/list/react-native";
import type { HarnessMessage } from "@opencuria/chat-core/harness";
import { prop } from "../../ui/testing.fixtures";
import { ThemeProvider } from "../../ui/theme";
import type { EndPullScrollHandlers } from "../EndPull";
import {
  EmptyTranscript,
  JumpToLatest,
  TranscriptList,
} from "./TranscriptList";
import { styles } from "./transcriptShared";

type Fixtures = typeof import("../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("@legendapp/list/keyboard", () =>
  jest
    .requireActual<Fixtures>("../../ui/testing.fixtures")
    .keyboardLegendList(() => ({
      scrollToEnd: () => Promise.resolve(),
      nearEnd: { current: true },
      nearEndListeners: new Set(),
    })),
);

const message = (id: string, clientKey?: string): HarnessMessage => ({
  id,
  session_id: "s1",
  role: "user",
  content: `Prompt ${id}`,
  parts: [],
  ...(clientKey ? { client_key: clientKey } : {}),
});

function handlers(): EndPullScrollHandlers {
  return {
    onScroll: jest.fn(),
    onScrollBeginDrag: jest.fn(),
    onScrollEndDrag: jest.fn(),
    onMomentumScrollBegin: jest.fn(),
    onMomentumScrollEnd: jest.fn(),
  };
}

const scrollEvent = {
  nativeEvent: {
    contentOffset: { x: 0, y: 10 },
    contentSize: { width: 300, height: 900 },
    layoutMeasurement: { width: 300, height: 600 },
  },
};

function isKeyExtractor(
  value: unknown,
): value is (message: HarnessMessage) => string {
  return typeof value === "function";
}

describe("TranscriptList", () => {
  function list(
    data: HarnessMessage[],
    renderItem: (info: { item: HarnessMessage }) => React.JSX.Element,
    scrollHandlers = handlers(),
  ) {
    const props = {
      listRef: createRef<LegendListRef>(),
      testID: "transcript",
      data,
      onViewableItemsChanged: jest.fn(),
      onReady: jest.fn(),
      topInset: 40,
      scrollHandlers,
    };
    const view = render(
      <ThemeProvider>
        <TranscriptList {...props} renderItem={renderItem} />
      </ThemeProvider>,
    );
    return {
      ...props,
      rerender: (next: typeof renderItem) => {
        view.rerender(
          <ThemeProvider>
            <TranscriptList {...props} renderItem={next} />
          </ThemeProvider>,
        );
      },
    };
  }

  it("keeps a sent prompt's row when the server's copy replaces it", () => {
    list([message("m1", "local-user-1"), message("m2")], ({ item }) => (
      <Text>{item.content}</Text>
    ));
    const keyExtractor = prop(screen.getByTestId("transcript"), "keyExtractor");
    if (!isKeyExtractor(keyExtractor)) throw new Error("no key extractor");
    expect(keyExtractor(message("m1", "local-user-1"))).toBe("local-user-1");
    expect(keyExtractor(message("m2"))).toBe("m2");
  });

  it("re-renders its rows for a new row renderer", () => {
    const view = list([message("m1")], ({ item }) => (
      <Text>{`A ${item.id}`}</Text>
    ));
    expect(screen.getByText("A m1")).toBeTruthy();
    view.rerender(({ item }) => <Text>{`B ${item.id}`}</Text>);
    expect(screen.getByText("B m1")).toBeTruthy();
  });

  it("leaves room for the header and hands scrolling to the end pull", () => {
    const scrollHandlers = handlers();
    list([message("m1")], () => <View />, scrollHandlers);
    const transcript = screen.getByTestId("transcript");
    expect(transcript).toHaveProp("contentContainerStyle", [
      styles.listContent,
      { paddingTop: styles.listContent.paddingTop + 40 },
    ]);
    fireEvent.scroll(transcript, scrollEvent);
    expect(scrollHandlers.onScroll).toHaveBeenCalled();
    expect(transcript).toHaveProp("initialScrollAtEnd", true);
    expect(transcript).toHaveProp("keyboardLiftBehavior", "whenAtEnd");
  });
});

describe("JumpToLatest", () => {
  function jump(visible: boolean) {
    const onPress = jest.fn();
    const spring = jest.spyOn(Animated, "spring").mockReturnValue({
      start: jest.fn(),
      stop: jest.fn(),
      reset: jest.fn(),
    });
    render(
      <ThemeProvider>
        <JumpToLatest visible={visible} onPress={onPress} />
      </ThemeProvider>,
    );
    return { onPress, spring };
  }

  it("springs in and scrolls to the latest message", () => {
    const { onPress, spring } = jump(true);
    expect(spring).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ toValue: 1 }),
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Scroll to latest message" }),
    );
    expect(onPress).toHaveBeenCalled();
    expect(
      screen.UNSAFE_queryAllByProps({ accessibilityElementsHidden: true }),
    ).toHaveLength(0);
    spring.mockRestore();
  });

  it("hides from touches and assistive technologies while hidden", () => {
    const { spring } = jump(false);
    expect(spring).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ toValue: 0 }),
    );
    expect(
      screen.queryByRole("button", { name: "Scroll to latest message" }),
    ).toBeNull();
    // iOS reads accessibilityElementsHidden, Android importantForAccessibility.
    expect(
      screen.UNSAFE_getAllByProps({
        accessibilityElementsHidden: true,
        importantForAccessibility: "no-hide-descendants",
        pointerEvents: "none",
      }).length,
    ).toBeGreaterThan(0);
    spring.mockRestore();
  });
});

describe("EmptyTranscript", () => {
  function empty(props: Partial<React.ComponentProps<typeof EmptyTranscript>>) {
    render(
      <ThemeProvider>
        <EmptyTranscript
          loading={false}
          text="Start a chat"
          topInset={0}
          testID="empty"
          scrollHandlers={handlers()}
          {...props}
        />
      </ThemeProvider>,
    );
  }

  it("greets a new chat", () => {
    empty({});
    expect(screen.getByText("Start a chat")).toBeTruthy();
    expect(screen.queryByTestId("chat-loading")).toBeNull();
  });

  it("shows a spinner while the chat loads", () => {
    empty({ loading: true, content: <Text>Suggestions</Text> });
    expect(screen.getByLabelText("Loading chat")).toBeTruthy();
    expect(screen.queryByText("Start a chat")).toBeNull();
    expect(screen.queryByText("Suggestions")).toBeNull();
  });

  it("shows the host's content in place of the greeting", () => {
    empty({ content: <Text>Suggestions</Text> });
    expect(screen.getByText("Suggestions")).toBeTruthy();
    expect(screen.queryByText("Start a chat")).toBeNull();
  });

  it("stays scrollable for the end pull", () => {
    const scrollHandlers = handlers();
    empty({ scrollHandlers });
    fireEvent.scroll(screen.getByTestId("empty"), scrollEvent);
    expect(scrollHandlers.onScroll).toHaveBeenCalled();
  });
});

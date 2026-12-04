/** State hooks of the chat transcript: visibility, order, end tracking. */
import type React from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { GestureResponderEvent } from "react-native";
import type {
  LegendListRef,
  OnViewableItemsChangedInfo,
} from "@legendapp/list/react-native";
import type { HarnessMessage, HarnessTodo } from "@opencuria/chat-core/harness";
import { findTodoAnchor } from "@opencuria/chat-core/harnessActivity";
import { sortHarnessMessages } from "@opencuria/chat-core/harnessSnapshots";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import { useLatest } from "../../ui/useLatest";
import { useChatLayout } from "../ChatLayout";
import {
  END_SLOP,
  distanceFromEnd,
  type EndPullScrollHandlers,
  type EndPullState,
} from "../EndPull";
import type { SelectionTouch } from "./transcriptShared";

/** Ids of the rows on screen; only they load their media. */
export function useVisibleMessages() {
  const [visible, setVisible] = useState(() => new Set<string>());
  const onViewableItemsChanged = useCallback(
    ({ viewableItems }: OnViewableItemsChangedInfo<HarnessMessage>) => {
      const next = new Set(
        viewableItems
          .filter((item) => item.isViewable)
          .map((item) => messageRenderKey(item.item)),
      );
      setVisible((previous) =>
        previous.size === next.size && [...next].every((id) => previous.has(id))
          ? previous
          : next,
      );
    },
    [],
  );
  return { visible, onViewableItemsChanged };
}

/**
 * The value of the latest render whose content (by its JSON) changed: hosts
 * pass a fresh clone per snapshot, but only new content should render again.
 */
export function useContentStable<T>(value: T): T {
  const key = JSON.stringify(value);
  const [stable, setStable] = useState({ key, value });
  if (stable.key !== key) setStable({ key, value });
  return stable.key === key ? stable.value : value;
}

/** Live replies have no server position yet; the shared rule keeps them last. */
export function useOrderedMessages(
  messages: HarnessMessage[],
  editingMessageId: string | null,
  listRef: React.RefObject<LegendListRef | null>,
): HarnessMessage[] {
  // An edit replaces everything after its prompt, so that is hidden meanwhile.
  const ordered = useMemo(() => {
    const sorted = sortHarnessMessages(messages);
    const edited = editingMessageId
      ? sorted.findIndex((message) => message.id === editingMessageId)
      : -1;
    return edited < 0 ? sorted : sorted.slice(0, edited + 1);
  }, [editingMessageId, messages]);
  // The prompt being edited becomes the end of the transcript.
  useEffect(() => {
    if (!editingMessageId) return;
    const frame = requestAnimationFrame(() => {
      void listRef.current?.scrollToEnd({ animated: true });
    });
    return () => {
      cancelAnimationFrame(frame);
    };
  }, [editingMessageId, listRef]);
  return ordered;
}

/**
 * "Scroll to latest" follows the list's own end tracking, which includes the
 * keyboard and composer insets and also reacts to content growing below. The
 * pull arms at the end with a little slack: the list's own flag is exact to a
 * point, while insets and fractional offsets keep a resting list a few points
 * short of it.
 */
export function useTranscriptEnd({
  listRef,
  hasMessages,
  pullState,
  pullScroll,
}: {
  listRef: React.RefObject<LegendListRef | null>;
  hasMessages: boolean;
  pullState: EndPullState;
  pullScroll: EndPullScrollHandlers;
}) {
  const { registerScrollToEnd } = useChatLayout();
  useEffect(
    () =>
      registerScrollToEnd(async () => {
        await listRef.current?.scrollToEnd({ animated: true });
      }),
    [registerScrollToEnd, listRef],
  );
  const [showJumpToLatest, setShowJumpToLatest] = useState(false);
  const updateAtEnd = useCallback(() => {
    const state = listRef.current?.getState();
    pullState.atEnd.set(
      !state || state.isAtEnd || state.distanceFromEnd <= END_SLOP,
    );
  }, [pullState, listRef]);
  useEffect(() => {
    const state = hasMessages ? listRef.current?.getState() : undefined;
    if (!state) {
      setShowJumpToLatest(false);
      pullState.atEnd.set(true);
      return;
    }
    setShowJumpToLatest(!state.isNearEnd);
    updateAtEnd();
    const stopNearEnd = state.listen("isNearEnd", (nearEnd) => {
      setShowJumpToLatest(!nearEnd);
      updateAtEnd();
    });
    const stopAtEnd = state.listen("isAtEnd", updateAtEnd);
    return () => {
      stopNearEnd();
      stopAtEnd();
    };
  }, [hasMessages, pullState, updateAtEnd, listRef]);
  const scrollHandlers = useMemo<EndPullScrollHandlers>(
    () => ({
      ...pullScroll,
      onScroll: (event) => {
        pullState.atEnd.set(
          distanceFromEnd(event) <= END_SLOP ||
            Boolean(listRef.current?.getState().isAtEnd),
        );
        pullScroll.onScroll(event);
      },
    }),
    [pullScroll, pullState, listRef],
  );
  const jumpToLatest = useCallback(() => {
    setShowJumpToLatest(false);
    void listRef.current?.scrollToEnd({ animated: true });
  }, [listRef]);
  return { showJumpToLatest, scrollHandlers, jumpToLatest };
}

/** The latest to-do call shows the session list in place of that call. */
export function useTodoAnchor(ordered: HarnessMessage[], todos: HarnessTodo[]) {
  const anchor = useMemo(
    () => (todos.length ? findTodoAnchor(ordered) : null),
    [todos.length, ordered],
  );
  return {
    todoMessageId: anchor?.messageId ?? null,
    todoPartId: anchor?.partId ?? null,
  };
}

/** Lets prompt rows learn where a touch on the transcript landed. */
export function usePromptSelection() {
  const promptSelection = useRef<SelectionTouch | null>(null);
  const touchTranscript = useCallback((event: GestureResponderEvent) => {
    promptSelection.current?.(event.nativeEvent.pageX, event.nativeEvent.pageY);
  }, []);
  return { promptSelection, touchTranscript };
}

/** A list mounting with its first rows hides them until they are placed. */
export function useListReady(hasMessages: boolean) {
  const [listReady, setListReady] = useState(false);
  if (!hasMessages && listReady) setListReady(false);
  const onListReady = useCallback(() => {
    setListReady(true);
  }, []);
  return { listReady, onListReady };
}

/**
 * A stable callback that calls the latest handler (`absent`'s result if the
 * host dropped it meanwhile); `undefined` without one.
 */
export function useLatestHandler<Args extends unknown[], Result>(
  handler: ((...args: Args) => Result) | undefined,
  absent: Result,
): ((...args: Args) => Result) | undefined {
  const latest = useLatest({ handler, absent });
  const stable = useCallback(
    (...args: Args): Result => {
      const current = latest();
      return current.handler ? current.handler(...args) : current.absent;
    },
    [latest],
  );
  return handler ? stable : undefined;
}

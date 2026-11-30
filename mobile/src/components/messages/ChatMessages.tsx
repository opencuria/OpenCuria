import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ActivityIndicator,
  Animated,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
  View,
  type GestureResponderEvent,
} from "react-native";
import { KeyboardAwareLegendList } from "@legendapp/list/keyboard";
import Reanimated, { useAnimatedStyle } from "react-native-reanimated";
import type {
  LegendListRef,
  OnViewableItemsChangedInfo,
} from "@legendapp/list/react-native";
import { ArrowDown } from "lucide-react-native";
import type {
  HarnessMessage,
  HarnessPart,
  HarnessSession,
  HarnessTodo,
} from "@opencuria/chat-core/harness";
import { findTodoAnchor } from "@opencuria/chat-core/harnessActivity";
import { sortHarnessMessages } from "@opencuria/chat-core/harnessSnapshots";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import { type PublishedAppReference } from "@opencuria/chat-core/publishedApps";
import { useChromeTopInset, useHiddenBottom } from "../../ui/chromeInset";
import { useChatLayout } from "../ChatLayout";
import {
  END_SLOP,
  EndPullArea,
  EndPullHint,
  distanceFromEnd,
  useEndPull,
  useEndPullState,
  type EndPullScrollHandlers,
} from "../EndPull";
import { useTheme } from "../../ui/theme";
import { IconButton } from "../../ui/primitives";
import { TranscriptReadyContext } from "../PromptFlight";
import { chatImages, galleryFor, type MediaGallery } from "../chatGallery";
import {
  MediaGalleryContext,
  MediaViewer,
  type OpenMediaGallery,
} from "../MediaViewer";
import type { ChatMediaResolver } from "../useWorkspaceMedia";

import { MessageRow } from "./MessageRow";
import {
  PromptSelectionContext,
  PublishedAppContext,
  SelectionTouch,
  styles,
} from "./transcriptShared";

export interface ChatMessagesProps {
  messages: HarnessMessage[];
  sessions?: HarnessSession[];
  todos?: HarnessTodo[];
  busy?: boolean;
  loading?: boolean;
  streamingMessageId?: string | null;
  disabled?: boolean;
  resolveMedia?: ChatMediaResolver;
  /** Edits a sent prompt; the host moves it into the composer. */
  onEdit?: (message: HarnessMessage) => void;
  /**
   * The prompt being edited. The transcript ends with it and notes that
   * sending the edit restarts the chat from there.
   */
  editingMessageId?: string | null;
  onFork?: (messageId: string) => void | Promise<void>;
  onCopy?: (message: HarnessMessage, text: string) => void | Promise<void>;
  onOpenSubtask?: (childSessionId: string) => void;
  onRequestPartDetail?: (
    sessionId: string,
    partId: string,
  ) => Promise<HarnessPart | void>;
  onOpenFile?: (path: string) => void;
  /** Parent-owned handler for non-image tool attachments such as PDFs. */
  onOpenAttachment?: (attachment: {
    uri: string;
    filename: string;
    mime: string;
  }) => void;
  mediaScopeKey?: string | number;
  /** Extra top padding for host overlays such as status banners. */
  contentInsetTop?: number;
  /**
   * Pulling up past the newest message calls this (e.g. to open workspace
   * tools). Only a touch that starts while the transcript rests at its end
   * arms the pull; scrolling to the end never opens it.
   */
  onPullUpAtEnd?: () => void;
  /** Hint shown while pulling, such as "Git, Desktop, Terminal & Files". */
  pullUpLabel?: string;
  /** Renders an app the agent sent to the phone, e.g. with an install button. */
  renderPublishedApp?: (app: PublishedAppReference) => React.ReactNode;
  /** Shown in place of an empty chat; defaults to an invitation to ask. */
  emptyText?: string;
  /** Replaces `emptyText`, e.g. the first-run setup guide. */
  emptyContent?: React.ReactNode;
  testID?: string;
}

const VIEWABILITY = { itemVisiblePercentThreshold: 1 };
/** Stay pinned to the newest output while it streams in and grows. */
const FOLLOW_END = {
  animated: false,
  on: { dataChange: true, itemLayout: true, layout: true },
};

/**
 * Native ordered transcript. It fills the chat and scrolls beneath the header
 * and the docked composer; the keyboard shifts its content, never its layout.
 * While the reader stays at the end it follows new and streaming output.
 */
export function ChatMessages({
  messages,
  todos = [],
  busy = false,
  loading = false,
  streamingMessageId,
  disabled = false,
  resolveMedia,
  onEdit,
  editingMessageId = null,
  onFork,
  onCopy,
  onOpenSubtask,
  onRequestPartDetail,
  onOpenFile,
  onOpenAttachment,
  mediaScopeKey,
  contentInsetTop = 0,
  onPullUpAtEnd,
  pullUpLabel = "Workspace tools",
  renderPublishedApp,
  emptyText = "What can I help with?",
  emptyContent,
  testID = "chat-messages",
}: ChatMessagesProps): React.JSX.Element {
  const { theme } = useTheme();
  const layout = useChatLayout();
  const pullState = useEndPullState();
  const pull = useEndPull(pullState, loading ? undefined : onPullUpAtEnd);
  // Messages scroll beneath translucent navigation chrome and host overlays.
  const topInset = useChromeTopInset() + contentInsetTop;
  const listRef = useRef<LegendListRef>(null);
  const promptSelection = useRef<SelectionTouch | null>(null);
  const touchTranscript = useCallback(
    (event: GestureResponderEvent) =>
      promptSelection.current?.(
        event.nativeEvent.pageX,
        event.nativeEvent.pageY,
      ),
    [],
  );
  const { registerScrollToEnd } = layout;
  useEffect(
    () =>
      registerScrollToEnd(async () => {
        await listRef.current?.scrollToEnd({ animated: true });
      }),
    [registerScrollToEnd],
  );
  const [showJumpToLatest, setShowJumpToLatest] = useState(false);
  const visibleMessageIds = useRef(new Set<string>());
  const [visibleMessageIdsState, setVisibleMessageIdsState] = useState(
    new Set<string>(),
  );
  const onViewableItemsChanged = useCallback(
    ({ viewableItems }: OnViewableItemsChangedInfo<HarnessMessage>) => {
      const next = new Set(
        viewableItems
          .filter((item) => item.isViewable)
          .map((item) => messageRenderKey(item.item)),
      );
      visibleMessageIds.current = next;
      setVisibleMessageIdsState((previous) =>
        previous.size === next.size && [...next].every((id) => previous.has(id))
          ? previous
          : next,
      );
    },
    [],
  );
  // Live replies have no server position yet; the shared rule keeps them last.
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
    return () => cancelAnimationFrame(frame);
  }, [editingMessageId]);
  // A tapped picture opens in a gallery of every picture in the chat, read
  // from the messages so it also reaches rows that are not rendered.
  const orderedRef = useRef(ordered);
  orderedRef.current = ordered;
  const [gallery, setGallery] = useState<MediaGallery | null>(null);
  const openGallery = useCallback<OpenMediaGallery>(
    (media, siblings) =>
      setGallery(galleryFor(media, chatImages(orderedRef.current), siblings)),
    [],
  );
  const viewer = gallery ? (
    <MediaViewer
      gallery={gallery}
      resolveMedia={resolveMedia}
      scope={String(mediaScopeKey ?? "")}
      onClose={() => setGallery(null)}
    />
  ) : null;
  // `todos` is a fresh clone per snapshot; its content decides the to-do card.
  const todosKey = JSON.stringify(todos);
  const liveTodos = useMemo(() => todos, [todosKey]);
  // The latest to-do call shows the session list in place of that call.
  const todoAnchor = useMemo(
    () => (liveTodos.length ? findTodoAnchor(ordered) : null),
    [liveTodos.length, ordered],
  );
  const todoMessageId = todoAnchor?.messageId ?? null;
  const todoPartId = todoAnchor?.partId ?? null;
  // Hosts often pass inline handlers. Stable ones keep `renderItem` unchanged
  // while a reply streams, so only the growing message renders again.
  const handleEdit = useLatestHandler(onEdit);
  const handleFork = useLatestHandler(onFork);
  const handleCopy = useLatestHandler(onCopy);
  const handleOpenSubtask = useLatestHandler(onOpenSubtask);
  const handleRequestPartDetail = useLatestHandler(onRequestPartDetail);
  const handleOpenFile = useLatestHandler(onOpenFile);
  const handleOpenAttachment = useLatestHandler(onOpenAttachment);
  const renderItem = useCallback(
    ({ item }: { item: HarnessMessage }) => (
      <MessageRow
        message={item}
        mediaVisible={visibleMessageIds.current.has(messageRenderKey(item))}
        mediaScopeKey={mediaScopeKey ?? item.session_id}
        disabled={disabled || busy}
        streaming={
          busy &&
          item.role === "assistant" &&
          (streamingMessageId
            ? item.id === streamingMessageId
            : item.completed_at == null)
        }
        resolveMedia={resolveMedia}
        todos={item.id === todoMessageId ? liveTodos : undefined}
        todoPartId={item.id === todoMessageId ? todoPartId : undefined}
        editing={item.id === editingMessageId}
        onEdit={handleEdit}
        onFork={handleFork}
        onCopy={handleCopy}
        onOpenSubtask={handleOpenSubtask}
        onRequestPartDetail={handleRequestPartDetail}
        onOpenFile={handleOpenFile}
        onOpenAttachment={handleOpenAttachment}
      />
    ),
    [
      busy,
      disabled,
      editingMessageId,
      handleCopy,
      handleEdit,
      handleFork,
      handleOpenAttachment,
      handleOpenFile,
      handleOpenSubtask,
      handleRequestPartDetail,
      liveTodos,
      resolveMedia,
      streamingMessageId,
      todoMessageId,
      todoPartId,
      visibleMessageIdsState,
      mediaScopeKey,
    ],
  );
  // A sent prompt keeps its row when the server's copy replaces it.
  const keyExtractor = useCallback(
    (message: HarnessMessage) => messageRenderKey(message),
    [],
  );
  // "Scroll to latest" follows the list's own end tracking, which includes the
  // keyboard and composer insets and also reacts to content growing below.
  const hasMessages = !loading && ordered.length > 0;
  // A list mounting with its first rows hides them until they are placed.
  const [listReady, setListReady] = useState(false);
  if (!hasMessages && listReady) setListReady(false);
  const onListReady = useCallback(() => setListReady(true), []);
  /**
   * The pull arms at the end with a little slack: the list's own flag is
   * exact to a point, while insets and fractional offsets keep a resting list
   * a few points short of it.
   */
  const updateAtEnd = useCallback(() => {
    const state = listRef.current?.getState();
    pullState.atEnd.value =
      !state || state.isAtEnd || state.distanceFromEnd <= END_SLOP;
  }, [pullState]);
  useEffect(() => {
    const state = hasMessages ? listRef.current?.getState() : undefined;
    if (!state) {
      setShowJumpToLatest(false);
      pullState.atEnd.value = true;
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
  }, [hasMessages, pullState, updateAtEnd]);
  const pullScroll = pull.scroll;
  const scrollHandlers = useMemo<EndPullScrollHandlers>(
    () => ({
      ...pullScroll,
      onScroll: (event) => {
        pullState.atEnd.value =
          distanceFromEnd(event) <= END_SLOP ||
          Boolean(listRef.current?.getState().isAtEnd);
        pullScroll.onScroll(event);
      },
    }),
    [pullScroll, pullState],
  );
  const pullHint =
    !loading && onPullUpAtEnd ? (
      <EndPullHint
        progress={pull.progress}
        ready={pull.ready}
        label={pullUpLabel}
        bottom={layout.dockOffset + 12}
      />
    ) : null;
  const jumpToLatest = useCallback(() => {
    setShowJumpToLatest(false);
    void listRef.current?.scrollToEnd({ animated: true });
  }, []);

  if (!hasMessages) {
    return (
      <View style={styles.listRoot}>
        <EndPullArea gesture={pull.gesture}>
          <View style={styles.listRoot} collapsable={false}>
            <EmptyTranscript
              loading={loading}
              text={emptyText}
              content={emptyContent}
              topInset={topInset}
              testID={testID}
              scrollHandlers={pullScroll}
            />
          </View>
        </EndPullArea>
        {pullHint}
      </View>
    );
  }

  return (
    <MediaGalleryContext.Provider value={openGallery}>
      <PublishedAppContext.Provider value={renderPublishedApp ?? null}>
        <TranscriptReadyContext.Provider value={listReady}>
          <PromptSelectionContext.Provider value={promptSelection}>
            <View style={styles.listRoot} onTouchStart={touchTranscript}>
              <EndPullArea gesture={pull.gesture}>
                <View style={styles.listRoot} collapsable={false}>
                  <KeyboardAwareLegendList
                    ref={listRef}
                    testID={testID}
                    data={ordered}
                    renderItem={renderItem}
                    // Rendered rows update only for new item data or extraData, not for
                    // a new renderItem. Row state such as media visibility lives in its
                    // closure, so the callback itself is the extra data.
                    extraData={renderItem}
                    keyExtractor={keyExtractor}
                    estimatedItemSize={220}
                    drawDistance={600}
                    onViewableItemsChanged={onViewableItemsChanged}
                    viewabilityConfig={VIEWABILITY}
                    initialScrollAtEnd
                    onReady={onListReady}
                    maintainScrollAtEnd={FOLLOW_END}
                    maintainVisibleContentPosition
                    recycleItems={false}
                    contentInsetEndAdjustment={layout.dockHeight}
                    keyboardOffset={layout.keyboardOffset}
                    keyboardLiftBehavior="whenAtEnd"
                    // Short transcripts must stay draggable in the inset area, so the
                    // keyboard can be pulled down from anywhere (facebook/react-native#54123).
                    applyWorkaroundForContentInsetHitTestBug={
                      Platform.OS === "ios"
                    }
                    keyboardDismissMode={layout.keyboardDismissMode}
                    keyboardShouldPersistTaps="handled"
                    // Insets are owned by the keyboard-aware list, never by UIKit.
                    automaticallyAdjustContentInsets={false}
                    contentInsetAdjustmentBehavior="never"
                    showsVerticalScrollIndicator={false}
                    contentContainerStyle={[
                      styles.listContent,
                      { paddingTop: styles.listContent.paddingTop + topInset },
                    ]}
                    style={{ backgroundColor: theme.background }}
                    {...scrollHandlers}
                    scrollEventThrottle={16}
                  />
                </View>
              </EndPullArea>
              <JumpToLatest visible={showJumpToLatest} onPress={jumpToLatest} />
              {pullHint}
            </View>
          </PromptSelectionContext.Provider>
        </TranscriptReadyContext.Provider>
      </PublishedAppContext.Provider>
      {viewer}
    </MediaGalleryContext.Provider>
  );
}

/** Floats just above the composer and rides along with the keyboard. */
function JumpToLatest({
  visible,
  onPress,
}: {
  visible: boolean;
  onPress: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { dockOffset, dockTranslateY } = useChatLayout();
  const lift = useHiddenBottomLift(1);
  const appearance = useRef(new Animated.Value(visible ? 1 : 0)).current;
  useEffect(() => {
    Animated.spring(appearance, {
      toValue: visible ? 1 : 0,
      speed: 28,
      bounciness: 0,
      useNativeDriver: true,
    }).start();
  }, [appearance, visible]);
  const style = useMemo(
    () => [
      styles.jumpButton,
      {
        opacity: appearance,
        transform: [
          { translateY: Animated.add(dockTranslateY, -(dockOffset + 10)) },
          {
            scale: appearance.interpolate({
              inputRange: [0, 1],
              outputRange: [0.8, 1],
            }),
          },
        ],
      },
    ],
    [appearance, dockOffset, dockTranslateY],
  );
  return (
    <Reanimated.View
      pointerEvents="box-none"
      style={[StyleSheet.absoluteFill, lift]}
    >
      <Animated.View
        pointerEvents={visible ? "box-none" : "none"}
        accessibilityElementsHidden={!visible}
        importantForAccessibility={visible ? "auto" : "no-hide-descendants"}
        style={style}
      >
        <IconButton
          icon={<ArrowDown size={20} color={theme.text} />}
          symbol="arrow.down"
          tone="floating"
          label="Scroll to latest message"
          onPress={onPress}
          testID="chat-scroll-to-latest"
        />
      </Animated.View>
    </Reanimated.View>
  );
}

/**
 * Raises content by a share of the layout's part below the visible area
 * (`HiddenBottomContext`), on the UI thread: 1 keeps it above the docked
 * composer, ½ centers it in what remains visible.
 */
function useHiddenBottomLift(share: number) {
  const hiddenBottom = useHiddenBottom();
  return useAnimatedStyle(() => ({
    transform: [{ translateY: -hiddenBottom.value * share }],
  }));
}

/**
 * New chats greet in the middle of the space left between header, composer
 * and keyboard. It still scrolls, so the keyboard can be dragged away here too.
 */
function EmptyTranscript({
  loading,
  text,
  content,
  topInset,
  testID,
  scrollHandlers,
}: {
  loading: boolean;
  text: string;
  content?: React.ReactNode;
  topInset: number;
  testID: string;
  scrollHandlers: EndPullScrollHandlers;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { dockOffset, dockTranslateY, keyboardDismissMode } = useChatLayout();
  const lift = useHiddenBottomLift(0.5);
  const centered = useMemo(
    () => ({
      transform: [
        {
          translateY: Animated.add(
            Animated.multiply(dockTranslateY, 0.5),
            (topInset - dockOffset) / 2,
          ),
        },
      ],
    }),
    [dockOffset, dockTranslateY, topInset],
  );
  return (
    <ScrollView
      testID={testID}
      style={{ backgroundColor: theme.background }}
      contentContainerStyle={[
        styles.empty,
        content ? styles.emptyContent : null,
      ]}
      keyboardDismissMode={keyboardDismissMode}
      keyboardShouldPersistTaps="handled"
      showsVerticalScrollIndicator={false}
      alwaysBounceVertical
      scrollEventThrottle={16}
      {...scrollHandlers}
    >
      <Reanimated.View style={[lift, content ? styles.emptyFill : null]}>
        <Animated.View style={[centered, content ? styles.emptyFill : null]}>
          {loading ? (
            <ActivityIndicator
              testID="chat-loading"
              accessibilityLabel="Loading chat"
              color={theme.mutedText}
            />
          ) : (
            (content ?? (
              <Text style={[styles.emptyTitle, { color: theme.text }]}>
                {text}
              </Text>
            ))
          )}
        </Animated.View>
      </Reanimated.View>
    </ScrollView>
  );
}

/** A stable callback that calls the latest handler; `undefined` without one. */
function useLatestHandler<Handler extends (...args: never[]) => unknown>(
  handler: Handler | undefined,
): Handler | undefined {
  const latest = useRef(handler);
  latest.current = handler;
  const stable = useCallback(
    (...args: Parameters<Handler>) => latest.current?.(...args),
    [],
  ) as unknown as Handler;
  return handler ? stable : undefined;
}

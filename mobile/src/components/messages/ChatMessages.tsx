import React, { useCallback, useMemo, useRef, useState } from "react";
import { View } from "react-native";
import type { LegendListRef } from "@legendapp/list/react-native";
import type {
  HarnessMessage,
  HarnessSession,
  HarnessTodo,
} from "@opencuria/chat-core/harness";
import type { MessageSkill } from "@opencuria/chat-core/messageSkills";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import { useChromeTopInset } from "../../ui/chromeInset";
import { useChatLayout } from "../ChatLayout";
import {
  EndPullArea,
  EndPullHint,
  useEndPull,
  useEndPullState,
} from "../EndPull";
import { useContentStable } from "../../ui/useContentStable";
import { useLatest } from "../../ui/useLatest";
import { TranscriptReadyContext } from "../PromptFlight";
import { chatImages, galleryFor, type MediaGallery } from "../chatGallery";
import {
  MediaGalleryContext,
  MediaViewer,
  type OpenMediaGallery,
} from "../MediaViewer";

import type {
  CopyMessage,
  EditMessage,
  ForkMessage,
  OpenFile,
  OpenSubtask,
  RenderPublishedApp,
  RequestPartDetail,
} from "./ChatMessages.types";
import type { ChatMediaResolver } from "../useWorkspaceMedia";
import { MessageRow } from "./MessageRow";
import {
  EmptyTranscript,
  JumpToLatest,
  TranscriptList,
} from "./TranscriptList";
import {
  useLatestHandler,
  useListReady,
  useOrderedMessages,
  usePromptSelection,
  useTodoAnchor,
  useTranscriptEnd,
  useVisibleMessages,
} from "./transcriptState";
import {
  DesktopControlContext,
  PromptSelectionContext,
  type PromptSelection,
  PublishedAppContext,
  SkillsContext,
  styles,
} from "./transcriptShared";

export interface ChatMessagesProps {
  messages: HarnessMessage[];
  sessions?: HarnessSession[] | undefined;
  todos?: HarnessTodo[] | undefined;
  /** Names the skills prompts were sent with. */
  skills?: readonly MessageSkill[] | undefined;
  busy?: boolean | undefined;
  loading?: boolean | undefined;
  streamingMessageId?: string | null | undefined;
  disabled?: boolean | undefined;
  resolveMedia?: ChatMediaResolver | undefined;
  onEdit?: EditMessage | undefined;
  /**
   * The prompt being edited. The transcript ends with it and notes that
   * sending the edit restarts the chat from there.
   */
  editingMessageId?: string | null | undefined;
  onFork?: ForkMessage | undefined;
  onCopy?: CopyMessage | undefined;
  onOpenSubtask?: OpenSubtask | undefined;
  onRequestPartDetail?: RequestPartDetail | undefined;
  onOpenFile?: OpenFile | undefined;
  mediaScopeKey?: string | number | undefined;
  /** Extra top padding for host overlays such as status banners. */
  contentInsetTop?: number | undefined;
  /**
   * Pulling up past the newest message calls this (e.g. to open workspace
   * tools). Only a touch that starts while the transcript rests at its end
   * arms the pull; scrolling to the end never opens it.
   */
  onPullUpAtEnd?: (() => void) | undefined;
  /** Hint shown while pulling, such as "Git, Desktop, Terminal & Files". */
  pullUpLabel?: string | undefined;
  renderPublishedApp?: RenderPublishedApp | undefined;
  /** Opens the workspace desktop an agent asked the user to take over. */
  onOpenDesktop?: (() => void) | undefined;
  /** Shown in place of an empty chat; defaults to an invitation to ask. */
  emptyText?: string | undefined;
  /** Replaces `emptyText`, e.g. the first-run setup guide. */
  emptyContent?: React.ReactNode | undefined;
  testID?: string | undefined;
}

const NO_TODOS: HarnessTodo[] = [];
const NO_SKILLS: readonly MessageSkill[] = [];
const NO_PART_DETAIL: Promise<undefined> = Promise.resolve(undefined);

/**
 * A tapped picture opens in a gallery of every picture in the chat, read
 * from the messages so it also reaches rows that are not rendered.
 */
function useChatGallery({
  ordered,
  resolveMedia,
  mediaScopeKey,
}: {
  ordered: HarnessMessage[];
  resolveMedia: ChatMediaResolver | undefined;
  mediaScopeKey: string | number | undefined;
}) {
  const latestOrdered = useLatest(ordered);
  const [gallery, setGallery] = useState<MediaGallery | null>(null);
  const openGallery = useCallback<OpenMediaGallery>(
    (media, siblings) => {
      setGallery(galleryFor(media, chatImages(latestOrdered()), siblings));
    },
    [latestOrdered],
  );
  const viewer = gallery ? (
    <MediaViewer
      gallery={gallery}
      resolveMedia={resolveMedia}
      scope={String(mediaScopeKey ?? "")}
      onClose={() => {
        setGallery(null);
      }}
    />
  ) : null;
  return { openGallery, viewer };
}

/** What every transcript row shares, besides its message. */
interface RowContext {
  visible: Set<string>;
  mediaScopeKey: string | number | undefined;
  disabled: boolean;
  busy: boolean;
  streamingMessageId: string | null | undefined;
  resolveMedia: ChatMediaResolver | undefined;
  todoMessageId: string | null;
  todos: HarnessTodo[];
  todoPartId: string | null;
  editingMessageId: string | null;
  handlers: RowHandlers;
}

interface RowHandlers {
  onEdit: EditMessage | undefined;
  onFork: ForkMessage | undefined;
  onCopy: CopyMessage | undefined;
  onOpenSubtask: OpenSubtask | undefined;
  onRequestPartDetail: RequestPartDetail | undefined;
  onOpenFile: OpenFile | undefined;
}

function isStreaming(item: HarnessMessage, row: RowContext): boolean {
  if (!row.busy || item.role !== "assistant") return false;
  return row.streamingMessageId
    ? item.id === row.streamingMessageId
    : item.completed_at == null;
}

function renderRow(item: HarnessMessage, row: RowContext): React.JSX.Element {
  const hostsTodos = item.id === row.todoMessageId;
  return (
    <MessageRow
      message={item}
      mediaVisible={row.visible.has(messageRenderKey(item))}
      mediaScopeKey={row.mediaScopeKey ?? item.session_id}
      disabled={row.disabled || row.busy}
      streaming={isStreaming(item, row)}
      resolveMedia={row.resolveMedia}
      todos={hostsTodos ? row.todos : undefined}
      todoPartId={hostsTodos ? row.todoPartId : undefined}
      editing={item.id === row.editingMessageId}
      {...row.handlers}
    />
  );
}

/**
 * Hosts often pass inline handlers. Stable ones keep `renderItem` unchanged
 * while a reply streams, so only the growing message renders again.
 */
function useRowHandlers(props: ChatMessagesProps): RowHandlers {
  const onEdit = useLatestHandler(props.onEdit, undefined);
  const onFork = useLatestHandler(props.onFork, undefined);
  const onCopy = useLatestHandler(props.onCopy, undefined);
  const onOpenSubtask = useLatestHandler(props.onOpenSubtask, undefined);
  const onRequestPartDetail = useLatestHandler(
    props.onRequestPartDetail,
    NO_PART_DETAIL,
  );
  const onOpenFile = useLatestHandler(props.onOpenFile, undefined);
  return useMemo(
    () => ({
      onEdit,
      onFork,
      onCopy,
      onOpenSubtask,
      onRequestPartDetail,
      onOpenFile,
    }),
    [onEdit, onFork, onCopy, onOpenSubtask, onRequestPartDetail, onOpenFile],
  );
}

/** Context providers every rendered transcript row reads. */
function TranscriptContexts({
  openGallery,
  host,
  listReady,
  promptSelection,
  children,
}: {
  openGallery: OpenMediaGallery;
  /** What the host renders and opens for the transcript's cards. */
  host: Pick<
    ChatMessagesProps,
    "renderPublishedApp" | "onOpenDesktop" | "skills"
  >;
  listReady: boolean;
  promptSelection: PromptSelection;
  children: React.ReactNode;
}): React.JSX.Element {
  // Stable while the host passes inline handlers: cards do not re-render.
  const openDesktop = useLatestHandler(host.onOpenDesktop, undefined);
  return (
    <MediaGalleryContext.Provider value={openGallery}>
      <PublishedAppContext.Provider value={host.renderPublishedApp ?? null}>
        <DesktopControlContext.Provider value={openDesktop ?? null}>
          <TranscriptReadyContext.Provider value={listReady}>
            <PromptSelectionContext.Provider value={promptSelection}>
              <SkillsContext.Provider value={host.skills ?? NO_SKILLS}>
                {children}
              </SkillsContext.Provider>
            </PromptSelectionContext.Provider>
          </TranscriptReadyContext.Provider>
        </DesktopControlContext.Provider>
      </PublishedAppContext.Provider>
    </MediaGalleryContext.Provider>
  );
}

/**
 * The list's row renderer. It changes only with what rows show, so a reply
 * streaming in renders only the growing message again.
 */
function useRenderItem(
  props: ChatMessagesProps,
  ordered: HarnessMessage[],
  visible: Set<string>,
): (info: { item: HarnessMessage }) => React.JSX.Element {
  const todos = useContentStable(props.todos ?? NO_TODOS);
  const { todoMessageId, todoPartId } = useTodoAnchor(ordered, todos);
  const handlers = useRowHandlers(props);
  const { mediaScopeKey, streamingMessageId, resolveMedia } = props;
  const disabled = props.disabled ?? false;
  const busy = props.busy ?? false;
  const editingMessageId = props.editingMessageId ?? null;
  return useCallback(
    ({ item }: { item: HarnessMessage }) =>
      renderRow(item, {
        visible,
        mediaScopeKey,
        disabled,
        busy,
        streamingMessageId,
        resolveMedia,
        todos,
        todoMessageId,
        todoPartId,
        editingMessageId,
        handlers,
      }),
    [
      visible,
      mediaScopeKey,
      disabled,
      busy,
      streamingMessageId,
      resolveMedia,
      todos,
      todoMessageId,
      todoPartId,
      editingMessageId,
      handlers,
    ],
  );
}

/** The pull hint, while a pull up past the end can open something. */
function PullHint({
  pull,
  enabled,
  label,
}: {
  pull: ReturnType<typeof useEndPull>;
  enabled: boolean;
  label: string | undefined;
}): React.JSX.Element | null {
  const layout = useChatLayout();
  if (!enabled) return null;
  return (
    <EndPullHint
      progress={pull.progress}
      ready={pull.ready}
      label={label ?? "Workspace tools"}
      bottom={layout.dockOffset + 12}
    />
  );
}

/** A chat without messages: the greeting, the setup guide or loading. */
function EmptyChat({
  pull,
  loading,
  text,
  content,
  topInset,
  testID,
  children,
}: {
  pull: ReturnType<typeof useEndPull>;
  loading: boolean;
  text: string | undefined;
  content: React.ReactNode;
  topInset: number;
  testID: string;
  /** The pull hint. */
  children: React.ReactNode;
}): React.JSX.Element {
  return (
    <View style={styles.listRoot}>
      <EndPullArea gesture={pull.gesture}>
        <View style={styles.listRoot} collapsable={false}>
          <EmptyTranscript
            loading={loading}
            text={text ?? "What can I help with?"}
            content={content}
            topInset={topInset}
            testID={testID}
            scrollHandlers={pull.scroll}
          />
        </View>
      </EndPullArea>
      {children}
    </View>
  );
}

/**
 * Native ordered transcript. It fills the chat and scrolls beneath the header
 * and the docked composer; the keyboard shifts its content, never its layout.
 * While the reader stays at the end it follows new and streaming output.
 */
export function ChatMessages(props: ChatMessagesProps): React.JSX.Element {
  const { loading = false, onPullUpAtEnd } = props;
  const testID = props.testID ?? "chat-messages";
  const pullState = useEndPullState();
  const pull = useEndPull(pullState, loading ? undefined : onPullUpAtEnd);
  // Messages scroll beneath translucent navigation chrome and host overlays.
  const topInset = useChromeTopInset() + (props.contentInsetTop ?? 0);
  const listRef = useRef<LegendListRef>(null);
  const { promptSelection, touchTranscript } = usePromptSelection();
  const { visible, onViewableItemsChanged } = useVisibleMessages();
  const ordered = useOrderedMessages(
    props.messages,
    props.editingMessageId ?? null,
    listRef,
  );
  const { openGallery, viewer } = useChatGallery({
    ordered,
    resolveMedia: props.resolveMedia,
    mediaScopeKey: props.mediaScopeKey,
  });
  const renderItem = useRenderItem(props, ordered, visible);
  const hasMessages = !loading && ordered.length > 0;
  const { listReady, onListReady } = useListReady(hasMessages);
  const end = useTranscriptEnd({
    listRef,
    hasMessages,
    pullState,
    pullScroll: pull.scroll,
  });
  const pullHint = (
    <PullHint
      pull={pull}
      enabled={!loading && Boolean(onPullUpAtEnd)}
      label={props.pullUpLabel}
    />
  );

  if (!hasMessages)
    return (
      <EmptyChat
        pull={pull}
        loading={loading}
        text={props.emptyText}
        content={props.emptyContent}
        topInset={topInset}
        testID={testID}
      >
        {pullHint}
      </EmptyChat>
    );

  return (
    <TranscriptContexts
      openGallery={openGallery}
      host={props}
      listReady={listReady}
      promptSelection={promptSelection}
    >
      <View style={styles.listRoot} onTouchStart={touchTranscript}>
        <EndPullArea gesture={pull.gesture}>
          <View style={styles.listRoot} collapsable={false}>
            <TranscriptList
              listRef={listRef}
              testID={testID}
              data={ordered}
              renderItem={renderItem}
              onViewableItemsChanged={onViewableItemsChanged}
              onReady={onListReady}
              topInset={topInset}
              scrollHandlers={end.scrollHandlers}
            />
          </View>
        </EndPullArea>
        <JumpToLatest
          visible={end.showJumpToLatest}
          onPress={end.jumpToLatest}
        />
        {pullHint}
      </View>
      {viewer}
    </TranscriptContexts>
  );
}

/** One transcript row: a prompt, an answer with its activity, or a steer. */
import React, {
  memo,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { Text, View } from "react-native";
import { Copy, EllipsisVertical, GitBranch } from "lucide-react-native";
import type { HarnessMessage, HarnessTodo } from "@opencuria/chat-core/harness";
import { buildActivityMessageBlocks } from "@opencuria/chat-core/harnessActivity";
import { elapsedMs, formatElapsed } from "@opencuria/chat-core/formatElapsed";
import { getMessageCopyText } from "@opencuria/chat-core/harnessMessageCopy";
import { isOptimisticPrompt } from "@opencuria/chat-core/harnessSnapshots";
import { messageSkills } from "@opencuria/chat-core/messageSkills";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import {
  formatMessageUsage,
  resolveMessageUsage,
} from "@opencuria/chat-core/harnessUsage";
import { messagePublishedApps } from "@opencuria/chat-core/publishedApps";
import { SHOW_SENDING_AFTER_MS } from "../../state/messageOutbox";
import { useTheme } from "../../ui/theme";
import { Button, IconButton } from "../../ui/controls";
import { NativeModal } from "../../ui/NativeModal";
import { PromptImages } from "../PromptContent";
import { PromptFlight } from "../PromptFlight";
import { promptLayout } from "../promptBlocks";

import type {
  CopyMessage,
  EditMessage,
  ForkMessage,
  OpenFile,
  OpenSubtask,
  RequestPartDetail,
} from "./ChatMessages.types";
import type { ChatMediaResolver } from "../useWorkspaceMedia";
import { copyMessageText } from "./messageCopy";
import { PromptBubble, UserMessageContent } from "./PromptBubble";
import { BlockView } from "./ActivityBlocks";
import { PublishedAppBlock, TodoCard } from "./PartCards";
import { PromptSkills } from "./PromptSkills";
import {
  ACTION_ICON,
  ACTION_SIZE,
  SkillsContext,
  blockKey,
  formatTime,
  styles,
} from "./transcriptShared";

interface MessageRowProps {
  message: HarnessMessage;
  disabled?: boolean;
  resolveMedia?: ChatMediaResolver | undefined;
  onEdit?: EditMessage | undefined;
  onFork?: ForkMessage | undefined;
  onCopy?: CopyMessage | undefined;
  onOpenSubtask?: OpenSubtask | undefined;
  onRequestPartDetail?: RequestPartDetail | undefined;
  onOpenFile?: OpenFile | undefined;
  streaming: boolean;
  mediaVisible: boolean;
  mediaScopeKey?: string | number;
  /** Session to-dos, passed only to the message that hosts the to-do card. */
  todos?: HarnessTodo[] | undefined;
  /** The hosting `todowrite` part; null appends the card after the message. */
  todoPartId?: string | null | undefined;
  /** This prompt is being edited in the composer. */
  editing: boolean;
}

/** Copying a message and forking from an answer; failures stay quiet. */
function useMessageActions(
  message: HarnessMessage,
  copyText: string | null,
  { onCopy, onFork }: Pick<MessageRowProps, "onCopy" | "onFork">,
) {
  const fork = useCallback(async () => {
    try {
      await onFork?.(message.id);
    } catch {
      /* Parent owns the fork workflow and its failure feedback. */
    }
  }, [message.id, onFork]);
  const copy = useCallback(async () => {
    if (copyText) await copyMessageText(message, copyText, onCopy);
  }, [copyText, message, onCopy]);
  return { copy, fork };
}

/**
 * Editing a prompt; a prompt already being edited is not offered again and
 * a local echo has no server copy to edit yet.
 */
function editAction(
  message: HarnessMessage,
  {
    editing,
    disabled,
    onEdit,
  }: Pick<MessageRowProps, "editing" | "disabled" | "onEdit">,
): (() => void) | undefined {
  const editable =
    message.role === "user" &&
    !editing &&
    !disabled &&
    !message.id.startsWith("local-user-");
  if (!editable || !onEdit) return undefined;
  return () => {
    onEdit(message);
  };
}

/** The answer's blocks, the to-do card, the thinking cursor and sent apps. */
function AnswerBody(props: MessageRowProps): React.JSX.Element {
  const { message, streaming, todos, todoPartId } = props;
  const { theme } = useTheme();
  const showTodos = Boolean(todos?.length);
  const blocks = useMemo(
    () =>
      buildActivityMessageBlocks(
        [...message.parts].sort(
          (left, right) => (left.position ?? 0) - (right.position ?? 0),
        ),
        {
          todoPartId: showTodos ? (todoPartId ?? null) : null,
          finished: !streaming,
        },
      ),
    [message.parts, showTodos, todoPartId, streaming],
  );
  // Apps the agent sent show below the message, not where it sent them.
  const apps = useMemo(
    () => messagePublishedApps(message.parts),
    [message.parts],
  );
  const duration = elapsedMs(message.created_at, message.completed_at);
  return (
    <View style={styles.assistantBody}>
      {blocks.map((block, index) => (
        <BlockView
          key={blockKey(block, index)}
          block={block}
          elapsedLabel={duration === null ? "" : formatElapsed(duration)}
          streaming={streaming}
          todos={todos}
          mediaVisible={props.mediaVisible}
          mediaScopeKey={props.mediaScopeKey}
          resolveMedia={props.resolveMedia}
          onOpenFile={props.onOpenFile}
          onOpenSubtask={props.onOpenSubtask}
          onRequestPartDetail={props.onRequestPartDetail}
        />
      ))}
      {todos?.length && todoPartId === null ? <TodoCard todos={todos} /> : null}
      {streaming ? (
        <View
          accessibilityLabel="OpenCuria is responding"
          style={styles.streamingCursor}
        >
          <View
            style={[styles.cursorBar, { backgroundColor: theme.mutedText }]}
          />
          <Text style={{ color: theme.mutedText, fontSize: 13 }}>Thinking</Text>
        </View>
      ) : null}
      {apps.map((app) => (
        <PublishedAppBlock key={app.appId} app={app} />
      ))}
    </View>
  );
}

function ActionIcon({ Icon }: { Icon: typeof Copy }): React.JSX.Element {
  const { theme } = useTheme();
  return <Icon size={ACTION_ICON} strokeWidth={1.8} color={theme.mutedText} />;
}

/** Copy, fork and details below a finished answer. */
function AnswerActions({
  messageId,
  canCopy,
  canFork,
  onCopy,
  onFork,
  onDetails,
}: {
  messageId: string;
  canCopy: boolean;
  canFork: boolean;
  onCopy: () => void;
  onFork: () => void;
  onDetails: () => void;
}): React.JSX.Element {
  return (
    <View style={styles.messageActions}>
      <IconButton
        icon={<ActionIcon Icon={Copy} />}
        symbol="doc.on.doc"
        tone="quiet"
        size={ACTION_SIZE}
        label="Copy message"
        onPress={onCopy}
        disabled={!canCopy}
        testID={`chat-copy-${messageId}`}
      />
      {canFork ? (
        <IconButton
          icon={<ActionIcon Icon={GitBranch} />}
          symbol="arrow.triangle.branch"
          tone="quiet"
          size={ACTION_SIZE}
          label="Fork conversation from this answer"
          onPress={onFork}
          testID={`chat-fork-${messageId}`}
        />
      ) : null}
      <IconButton
        icon={<ActionIcon Icon={EllipsisVertical} />}
        symbol="info.circle"
        tone="quiet"
        size={ACTION_SIZE}
        label="Message details"
        onPress={onDetails}
        testID={`chat-message-menu-${messageId}`}
      />
    </View>
  );
}

/** Model, time and usage of a message. */
function MessageFacts({ message }: { message: HarnessMessage }) {
  const { theme } = useTheme();
  const usage = formatMessageUsage(resolveMessageUsage(message));
  return (
    <>
      {message.model ? (
        <Text selectable style={{ color: theme.mutedText, fontSize: 14 }}>
          {message.model}
        </Text>
      ) : null}
      {message.created_at ? (
        <Text style={{ color: theme.mutedText, fontSize: 13 }}>
          {formatTime(message.created_at)}
        </Text>
      ) : null}
      {usage ? (
        <Text style={{ color: theme.subtleText, fontSize: 13 }}>{usage}</Text>
      ) : null}
    </>
  );
}

/** The details sheet: copy, edit or fork, then the message's facts. */
function MessageDetails({
  message,
  open,
  onClose,
  canCopy,
  onCopy,
  onEdit,
  onFork,
}: {
  message: HarnessMessage;
  open: boolean;
  onClose: () => void;
  canCopy: boolean;
  onCopy: () => void;
  onEdit: (() => void) | undefined;
  onFork: (() => void) | undefined;
}): React.JSX.Element {
  const isUser = message.role === "user";
  const then = (action: () => void) => () => {
    onClose();
    action();
  };
  return (
    <NativeModal
      visible={open}
      onClose={onClose}
      title={isUser ? "Message" : "OpenCuria"}
      testID={`chat-message-actions-${message.id}`}
    >
      <Button
        title="Copy message"
        symbol="doc.on.doc"
        variant="ghost"
        disabled={!canCopy}
        onPress={then(onCopy)}
        testID={isUser ? `chat-copy-${message.id}` : undefined}
      />
      {onEdit ? (
        <Button
          symbol="pencil"
          title="Edit and run again"
          variant="ghost"
          onPress={then(onEdit)}
          testID={`chat-edit-action-${message.id}`}
        />
      ) : null}
      {onFork ? (
        <Button
          symbol="arrow.triangle.branch"
          title="Fork conversation from this answer"
          variant="ghost"
          onPress={then(onFork)}
        />
      ) : null}
      <MessageFacts message={message} />
    </NativeModal>
  );
}

/** A prompt: its bubble with its pictures and skills below. */
function PromptRow(
  props: MessageRowProps & {
    copyText: string | null;
    copy: () => void;
    onEditPrompt: (() => void) | undefined;
  },
): React.JSX.Element {
  const { message, mediaScopeKey, mediaVisible, resolveMedia } = props;
  const prompt = useMemo(
    () => promptLayout(message.content),
    [message.content],
  );
  const skills = messageSkills(message, useContext(SkillsContext));
  return (
    <>
      <PromptBubble
        messageId={message.id}
        text={props.copyText}
        sentAt={message.created_at}
        onCopy={props.copy}
        onEdit={props.onEditPrompt}
      >
        <UserMessageContent
          markdown={message.content}
          layout={prompt}
          mediaScopeKey={mediaScopeKey}
          mediaVisible={mediaVisible}
          resolveMedia={resolveMedia}
          onOpenFile={props.onOpenFile}
          selectable={false}
          testID={`chat-message-markdown-${message.id}`}
        />
      </PromptBubble>
      {prompt.images.length ? (
        <PromptImages
          images={prompt.images}
          resolveMedia={resolveMedia}
          mediaVisible={mediaVisible}
          mediaScopeKey={mediaScopeKey}
          testID={`chat-message-images-${message.id}`}
        />
      ) : null}
      <PromptSkills
        skills={skills}
        testID={`chat-message-skills-${message.id}`}
      />
      {isOptimisticPrompt(message) ? <SendingCaption /> : null}
    </>
  );
}

/** Shows after a moment: the server usually has the message sooner. */
function SendingCaption(): React.JSX.Element | null {
  const { theme } = useTheme();
  const [late, setLate] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => {
      setLate(true);
    }, SHOW_SENDING_AFTER_MS);
    return () => {
      clearTimeout(timer);
    };
  }, []);
  if (!late) return null;
  return (
    <Text
      style={[styles.sendingCaption, { color: theme.subtleText }]}
      testID="message-sending"
    >
      Sending…
    </Text>
  );
}

function EditHint({ messageId }: { messageId: string }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Text
      style={[styles.editHint, { color: theme.mutedText }]}
      testID={`chat-edit-hint-${messageId}`}
    >
      Editing this message restarts the chat from here.
    </Text>
  );
}

export const MessageRow = memo(function MessageRow(
  props: MessageRowProps,
): React.JSX.Element {
  const { message, streaming, disabled, editing, onFork } = props;
  const [actionsOpen, setActionsOpen] = useState(false);
  const isUser = message.role === "user";
  const copyText = getMessageCopyText(message, streaming);
  const actions = useMessageActions(message, copyText, props);
  const copy = () => void actions.copy();
  const fork = () => void actions.fork();
  const editPrompt = editAction(message, props);
  const forkable = !isUser && !disabled && Boolean(onFork);
  return (
    <MessageFrame message={message}>
      {isUser ? (
        <PromptRow
          {...props}
          copyText={copyText}
          copy={copy}
          onEditPrompt={editPrompt}
        />
      ) : (
        <AnswerBody {...props} />
      )}
      {editing ? <EditHint messageId={message.id} /> : null}
      {!isUser && !streaming ? (
        <AnswerActions
          messageId={message.id}
          canCopy={Boolean(copyText)}
          canFork={forkable}
          onCopy={copy}
          onFork={fork}
          onDetails={() => {
            setActionsOpen(true);
          }}
        />
      ) : null}
      <MessageDetails
        message={message}
        open={actionsOpen}
        onClose={() => {
          setActionsOpen(false);
        }}
        canCopy={Boolean(copyText)}
        onCopy={copy}
        onEdit={editPrompt}
        onFork={forkable && !streaming ? fork : undefined}
      />
    </MessageFrame>
  );
});

/** A row's frame; a prompt just sent flies into it from the composer. */
function MessageFrame({
  message,
  children,
}: React.PropsWithChildren<{ message: HarnessMessage }>): React.JSX.Element {
  const testID = `chat-message-${message.id}`;
  if (message.role !== "user")
    return (
      <View
        testID={testID}
        style={[styles.messageFrame, styles.assistantFrame]}
      >
        {children}
      </View>
    );
  return (
    <PromptFlight
      testID={testID}
      fly={isOptimisticPrompt(message)}
      flightKey={messageRenderKey(message)}
      style={[styles.messageFrame, styles.userFrame]}
    >
      {children}
    </PromptFlight>
  );
}

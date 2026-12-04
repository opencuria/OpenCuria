/** One transcript row: a prompt, an answer with its activity, or a steer. */
import React, { memo, useCallback, useMemo, useState } from "react";
import { Text, View } from "react-native";
import { Copy, EllipsisVertical, GitBranch } from "lucide-react-native";
import type { HarnessMessage, HarnessTodo } from "@opencuria/chat-core/harness";
import { buildActivityMessageBlocks } from "@opencuria/chat-core/harnessActivity";
import { elapsedMs, formatElapsed } from "@opencuria/chat-core/formatElapsed";
import { getMessageCopyText } from "@opencuria/chat-core/harnessMessageCopy";
import { isOptimisticPrompt } from "@opencuria/chat-core/harnessSnapshots";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import {
  formatMessageUsage,
  resolveMessageUsage,
} from "@opencuria/chat-core/harnessUsage";
import { messagePublishedApps } from "@opencuria/chat-core/publishedApps";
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
import { PromptBubble, UserMessageContent } from "./PromptBubble";
import { BlockView } from "./ActivityBlocks";
import { PublishedAppBlock, TodoCard } from "./PartCards";
import {
  ACTION_ICON,
  ACTION_SIZE,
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

export const MessageRow = memo(function MessageRow({
  message,
  streaming,
  disabled,
  resolveMedia,
  todos,
  todoPartId,
  editing,
  onEdit,
  onFork,
  onCopy,
  onOpenSubtask,
  onRequestPartDetail,
  onOpenFile,
  mediaVisible,
  mediaScopeKey,
}: MessageRowProps): React.JSX.Element {
  const { theme } = useTheme();
  const [actionsOpen, setActionsOpen] = useState(false);
  const isUser = message.role === "user";
  const prompt = useMemo(
    () => (isUser ? promptLayout(message.content) : null),
    [isUser, message.content],
  );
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
    () => (isUser ? [] : messagePublishedApps(message.parts)),
    [isUser, message.parts],
  );
  const duration = elapsedMs(message.created_at, message.completed_at);
  const elapsedLabel = duration === null ? "" : formatElapsed(duration);
  const copyText = getMessageCopyText(message, streaming);
  const forkMessage = useCallback(
    async (messageId: string) => {
      try {
        await onFork?.(messageId);
      } catch {
        /* Parent owns the fork workflow and its failure feedback. */
      }
    },
    [onFork],
  );
  const doCopy = useCallback(async () => {
    if (!copyText) return;
    try {
      const Clipboard = await import("expo-clipboard");
      await Clipboard.setStringAsync(copyText);
      try {
        await onCopy?.(message, copyText);
      } catch {
        /* Clipboard succeeded; parent callback is informational. */
      }
    } catch {
      /* Clipboard can be unavailable on a platform. */
    }
  }, [copyText, message, onCopy]);

  // A prompt already being edited is not offered again; a local echo has no
  // server copy to edit yet.
  const editPrompt =
    isUser &&
    !editing &&
    !disabled &&
    !message.id.startsWith("local-user-") &&
    onEdit
      ? () => {
          onEdit(message);
        }
      : undefined;

  return (
    <MessageFrame message={message}>
      {isUser ? (
        <PromptBubble
          messageId={message.id}
          text={copyText}
          sentAt={message.created_at}
          onCopy={() => {
            void doCopy();
          }}
          onEdit={editPrompt}
        >
          <UserMessageContent
            markdown={message.content}
            layout={prompt ?? undefined}
            mediaScopeKey={mediaScopeKey}
            mediaVisible={mediaVisible}
            resolveMedia={resolveMedia}
            onOpenFile={onOpenFile}
            selectable={false}
            testID={`chat-message-markdown-${message.id}`}
          />
        </PromptBubble>
      ) : (
        <View style={styles.assistantBody}>
          {blocks.map((block, index) => (
            <BlockView
              key={blockKey(block, index)}
              block={block}
              elapsedLabel={elapsedLabel}
              streaming={streaming}
              todos={todos}
              mediaVisible={mediaVisible}
              mediaScopeKey={mediaScopeKey}
              resolveMedia={resolveMedia}
              onOpenFile={onOpenFile}
              onOpenSubtask={onOpenSubtask}
              onRequestPartDetail={onRequestPartDetail}
            />
          ))}
          {todos?.length && todoPartId === null ? (
            <TodoCard todos={todos} />
          ) : null}
          {streaming ? (
            <View
              accessibilityLabel="OpenCuria is responding"
              style={styles.streamingCursor}
            >
              <View
                style={[styles.cursorBar, { backgroundColor: theme.mutedText }]}
              />
              <Text style={{ color: theme.mutedText, fontSize: 13 }}>
                Thinking
              </Text>
            </View>
          ) : null}
          {apps.map((app) => (
            <PublishedAppBlock key={app.appId} app={app} />
          ))}
        </View>
      )}
      {isUser && prompt?.images.length ? (
        <PromptImages
          images={prompt.images}
          resolveMedia={resolveMedia}
          mediaVisible={mediaVisible}
          mediaScopeKey={mediaScopeKey}
          testID={`chat-message-images-${message.id}`}
        />
      ) : null}
      {editing ? (
        <Text
          style={[styles.editHint, { color: theme.mutedText }]}
          testID={`chat-edit-hint-${message.id}`}
        >
          Editing this message restarts the chat from here.
        </Text>
      ) : null}
      {!isUser && !streaming ? (
        <View style={styles.messageActions}>
          <IconButton
            icon={
              <Copy
                size={ACTION_ICON}
                strokeWidth={1.8}
                color={theme.mutedText}
              />
            }
            symbol="doc.on.doc"
            tone="quiet"
            size={ACTION_SIZE}
            label="Copy message"
            onPress={() => {
              void doCopy();
            }}
            disabled={!copyText}
            testID={`chat-copy-${message.id}`}
          />
          {!disabled && onFork ? (
            <IconButton
              icon={
                <GitBranch
                  size={ACTION_ICON}
                  strokeWidth={1.8}
                  color={theme.mutedText}
                />
              }
              symbol="arrow.triangle.branch"
              tone="quiet"
              size={ACTION_SIZE}
              label="Fork conversation from this answer"
              onPress={() => {
                void forkMessage(message.id);
              }}
              testID={`chat-fork-${message.id}`}
            />
          ) : null}
          <IconButton
            icon={
              <EllipsisVertical
                size={ACTION_ICON}
                strokeWidth={1.8}
                color={theme.mutedText}
              />
            }
            symbol="info.circle"
            tone="quiet"
            size={ACTION_SIZE}
            label="Message details"
            onPress={() => {
              setActionsOpen(true);
            }}
            testID={`chat-message-menu-${message.id}`}
          />
        </View>
      ) : null}
      <NativeModal
        visible={actionsOpen}
        onClose={() => {
          setActionsOpen(false);
        }}
        title={isUser ? "Message" : "OpenCuria"}
        testID={`chat-message-actions-${message.id}`}
      >
        <Button
          title="Copy message"
          symbol="doc.on.doc"
          variant="ghost"
          disabled={!copyText}
          onPress={() => {
            void doCopy();
            setActionsOpen(false);
          }}
          testID={isUser ? `chat-copy-${message.id}` : undefined}
        />
        {editPrompt ? (
          <Button
            symbol="pencil"
            title="Edit and run again"
            variant="ghost"
            onPress={() => {
              setActionsOpen(false);
              editPrompt();
            }}
            testID={`chat-edit-action-${message.id}`}
          />
        ) : null}
        {!isUser && !disabled && !streaming && onFork ? (
          <Button
            symbol="arrow.triangle.branch"
            title="Fork conversation from this answer"
            variant="ghost"
            onPress={() => {
              setActionsOpen(false);
              void forkMessage(message.id);
            }}
          />
        ) : null}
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
        {formatMessageUsage(resolveMessageUsage(message)) ? (
          <Text style={{ color: theme.subtleText, fontSize: 13 }}>
            {formatMessageUsage(resolveMessageUsage(message))}
          </Text>
        ) : null}
      </NativeModal>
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

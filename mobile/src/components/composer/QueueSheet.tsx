/** Queued steers, scheduled messages and the run notice above the composer. */
import React from "react";
import {
  ActivityIndicator,
  Linking,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import {
  CalendarClock,
  CircleAlert,
  Clock,
  Ellipsis,
  Info,
  X,
} from "lucide-react-native";
import type { NoticeSheetState } from "@opencuria/chat-core/composerSheets";
import type {
  HarnessScheduledMessage,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import {
  availableAgain,
  noticeSegments,
} from "@opencuria/chat-core/runNoticeText";
import { formatSendTime } from "@opencuria/chat-core/sendLater";
import { NativeMenu, type NativeMenuAction } from "../../ui/NativeMenu";
import { IconButton } from "../../ui/controls";
import { useTheme } from "../../ui/theme";
import { useNow } from "../../ui/useNow";

import type { ComposerNotice, ComposerQueue } from "./ComposerSheets.types";
import { settle } from "./SheetHeader";

/** Single-line preview: line breaks and runs of whitespace collapse. */
function preview(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/**
 * Outgoing messages: steers waiting for the agent's next step, messages still
 * on their way to the server, then those scheduled for later. A scheduled row
 * opens its actions as a native menu.
 */
export function QueueSheet({
  steers,
  sending,
  scheduled,
  queue,
  onChangeTime,
}: {
  steers: HarnessSteer[];
  sending: HarnessSteer[];
  scheduled: HarnessScheduledMessage[];
  queue: ComposerQueue;
  onChangeTime?: ((message: HarnessScheduledMessage) => void) | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ScrollView
      accessibilityLabel="Outgoing messages"
      testID="composer-queue-sheet"
      style={[styles.shrink, { maxHeight: 216 }]}
      contentContainerStyle={styles.queue}
      keyboardShouldPersistTaps="handled"
      nestedScrollEnabled
      scrollsToTop={false}
    >
      {steers.map((steer) => (
        <View
          key={steer.id}
          testID="composer-queue-row"
          style={styles.queueRow}
        >
          <Clock size={17} color={theme.mutedText} />
          <QueueText caption="Queued for the next step" text={steer.content} />
          <IconButton
            symbol="xmark"
            icon={<X size={17} color={theme.mutedText} />}
            label="Withdraw queued message"
            tone="quiet"
            size={40}
            onPress={() => {
              void settle(() => queue.onWithdrawSteer(steer.id));
            }}
            testID="composer-queue-withdraw"
          />
        </View>
      ))}
      {sending.map((message) => (
        <View
          key={message.id}
          testID="composer-sending-row"
          style={styles.queueRow}
        >
          <ActivityIndicator size="small" color={theme.mutedText} />
          <QueueText caption="Sending…" text={message.content} />
        </View>
      ))}
      {scheduled.map((message) => (
        <ScheduledRow
          key={message.id}
          message={message}
          queue={queue}
          onChangeTime={onChangeTime}
        />
      ))}
    </ScrollView>
  );
}

function scheduledCaption(message: HarnessScheduledMessage): string {
  const when = formatSendTime(message.send_at);
  if (message.status === "sending") return "Sending…";
  return message.status === "failed"
    ? `Not sent · ${message.error || when}`
    : when;
}

function ScheduledIcon({
  status,
}: {
  status: HarnessScheduledMessage["status"];
}): React.JSX.Element {
  const { theme } = useTheme();
  if (status === "sending")
    return <ActivityIndicator size="small" color={theme.mutedText} />;
  return status === "failed" ? (
    <CircleAlert size={17} color={theme.danger} />
  ) : (
    <CalendarClock size={17} color={theme.mutedText} />
  );
}

/** Send now (or try again), change the time, edit or delete a message. */
function scheduledActions(
  message: HarnessScheduledMessage,
  queue: ComposerQueue,
  timeChangeable: boolean,
): NativeMenuAction[] {
  return [
    {
      id: "send",
      title: message.status === "failed" ? "Try again now" : "Send now",
      symbol: "paperplane",
      disabled: queue.canSendNow === false,
    },
    ...(timeChangeable
      ? [{ id: "time", title: "Change time", symbol: "clock" }]
      : []),
    { id: "edit", title: "Edit", symbol: "pencil" },
    { id: "delete", title: "Delete", symbol: "trash", destructive: true },
  ];
}

function ScheduledRow({
  message,
  queue,
  onChangeTime,
}: {
  message: HarnessScheduledMessage;
  queue: ComposerQueue;
  onChangeTime?: ((message: HarnessScheduledMessage) => void) | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  const sending = message.status === "sending";
  const failed = message.status === "failed";
  const caption = scheduledCaption(message);
  const content = (
    <View testID="composer-scheduled-row" style={styles.queueRow}>
      <ScheduledIcon status={message.status} />
      <QueueText
        caption={caption}
        captionColor={failed ? theme.danger : undefined}
        text={message.content}
      />
      {sending ? null : (
        <View style={styles.queueMore}>
          <Ellipsis size={18} color={theme.mutedText} />
        </View>
      )}
    </View>
  );
  if (sending) return content;
  const handlers: Record<string, () => void> = {
    send: () => void settle(() => queue.onSendNow(message.id)),
    time: () => onChangeTime?.(message),
    edit: () => void settle(() => queue.onEdit(message.id)),
    delete: () => void settle(() => queue.onDelete(message.id)),
  };
  return (
    <NativeMenu
      label={
        failed ? "Not sent" : `Scheduled · ${formatSendTime(message.send_at)}`
      }
      accessibilityLabel={`${caption}: ${preview(message.content)}`}
      testID={`composer-scheduled-menu-${message.id}`}
      actions={scheduledActions(message, queue, Boolean(onChangeTime))}
      onSelect={(id) => {
        handlers[id]?.();
      }}
    >
      {content}
    </NativeMenu>
  );
}

function QueueText({
  caption,
  captionColor,
  text,
}: {
  caption: string;
  captionColor?: string | undefined;
  text: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.queueText}>
      <Text
        numberOfLines={1}
        style={[
          styles.queueCaption,
          { color: captionColor ?? theme.mutedText },
        ]}
      >
        {caption}
      </Text>
      <Text numberOfLines={1} style={[styles.queueBody, { color: theme.text }]}>
        {preview(text)}
      </Text>
    </View>
  );
}

/** The words of a notice; its web addresses open in the browser. */
function NoticeText({ text }: { text: string }): React.JSX.Element {
  return (
    <>
      {noticeSegments(text).map(({ text: words, href }, index) =>
        href ? (
          <Text
            key={index}
            accessibilityRole="link"
            style={styles.noticeLink}
            onPress={() => {
              void Linking.openURL(href).catch(() => undefined);
            }}
          >
            {words}
          </Text>
        ) : (
          words
        ),
      )}
    </>
  );
}

/** When the account whose limit ended the run is available again. */
function RetryTime({ retryAt }: { retryAt: string }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Text
      style={[styles.queueCaption, { color: theme.mutedText }]}
      testID="composer-notice-retry"
    >
      {availableAgain(retryAt, useNow())}
    </Text>
  );
}

/**
 * The failed or stopped run, laid out like an outgoing message row. A long
 * error scrolls within the sheet and stays selectable for copying; when it may
 * be tried again does not scroll away.
 */
export function NoticeSheet({
  notice,
  onDismiss,
}: {
  notice: NoticeSheetState;
  onDismiss?: ComposerNotice["onDismiss"];
}): React.JSX.Element {
  const { theme } = useTheme();
  const failed = notice.tone === "error";
  return (
    <View
      accessibilityRole="alert"
      testID="composer-notice-sheet"
      style={styles.noticeRow}
    >
      <View style={styles.noticeIcon}>
        {failed ? (
          <CircleAlert size={17} color={theme.danger} />
        ) : (
          <Info size={17} color={theme.mutedText} />
        )}
      </View>
      <View style={styles.noticeBody}>
        <ScrollView
          style={styles.noticeScroll}
          contentContainerStyle={styles.noticeText}
          nestedScrollEnabled
          scrollsToTop={false}
        >
          {failed ? (
            <Text style={[styles.queueCaption, { color: theme.danger }]}>
              Run failed
            </Text>
          ) : null}
          <Text
            selectable
            style={[styles.queueBody, { color: theme.text }]}
            testID="composer-notice-text"
          >
            <NoticeText text={notice.text} />
          </Text>
        </ScrollView>
        {notice.retryAt ? <RetryTime retryAt={notice.retryAt} /> : null}
      </View>
      {onDismiss ? (
        <View style={styles.noticeIcon}>
          <IconButton
            symbol="xmark"
            icon={<X size={17} color={theme.mutedText} />}
            label="Dismiss"
            tone="quiet"
            size={40}
            onPress={() => {
              void settle(() => onDismiss(notice.messageId));
            }}
            testID="composer-notice-dismiss"
          />
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  shrink: { flexShrink: 1, minHeight: 0 },
  queue: { paddingVertical: 2 },
  queueRow: {
    minHeight: 52,
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingLeft: 16,
    paddingRight: 6,
  },
  queueText: { flex: 1, minWidth: 0, gap: 1 },
  queueCaption: { fontSize: 12, lineHeight: 16, fontVariant: ["tabular-nums"] },
  queueBody: { fontSize: 15, lineHeight: 20 },
  queueMore: {
    width: 40,
    height: 40,
    alignItems: "center",
    justifyContent: "center",
  },
  // A queue row that grows with a long error; icon and dismiss stay at the top.
  noticeRow: {
    minHeight: 52,
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingLeft: 16,
    paddingRight: 6,
  },
  noticeIcon: { alignSelf: "flex-start", height: 52, justifyContent: "center" },
  noticeBody: { flex: 1, minWidth: 0, gap: 1, paddingVertical: 8 },
  noticeScroll: { flexGrow: 0, maxHeight: 144 },
  noticeText: { gap: 1 },
  noticeLink: { textDecorationLine: "underline" },
});

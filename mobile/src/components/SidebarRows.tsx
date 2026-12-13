/** Rows of the workspace sidebar: conversations, workspaces and section headers. */
import React from "react";
import {
  ActivityIndicator,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import {
  ChevronDown,
  ChevronRight,
  CircleAlert,
  MessageCircle,
  MessageCircleQuestion,
  ShieldAlert,
  SquarePen,
} from "lucide-react-native";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { Workspace } from "@opencuria/client/types/workspaces";
import {
  conversationTitle,
  formatTimeAgo,
  isOperatingWorkspace,
  type WorkspaceConversationGroup,
} from "@opencuria/chat-core/conversationGroups";
import { isWorkspaceReadyForChat } from "@opencuria/chat-core/workspaceReadiness";
import { NativeContextMenu } from "../ui/ContextMenu";
import type { NativeMenuAction } from "../ui/NativeMenu";
import { useTheme, type OpenCuriaTheme } from "../ui/theme";

/** Chat titles use the platform body size, as in the Claude app. */
const TITLE_SIZE = Platform.OS === "ios" ? 17 : 16;
/** Matches the moment UIKit commits a context menu. */
const LONG_PRESS_MS = Platform.OS === "ios" ? 500 : 400;
const noop = () => undefined;
/** One chat: status icon, single-line title and a quiet time or workspace. */
export function ConversationRow({
  conversation,
  inbox,
  selected,
  actionsDisabled,
  offline,
  onPress,
  onAction,
}: {
  conversation: HarnessConversation;
  inbox: boolean;
  selected: boolean;
  actionsDisabled: boolean;
  /** Renaming, marking and deleting need the server. */
  offline: boolean;
  onPress: () => void;
  onAction: (action: string) => void;
}): React.JSX.Element {
  const title = conversationTitle(conversation);
  const busy = conversation.status === "busy";
  const status = conversation.needs_attention
    ? attentionLabel(conversation)
    : busy
      ? "Working"
      : conversation.unread
        ? "Unread"
        : "";
  const meta = inbox
    ? conversation.workspace_name
    : formatTimeAgo(conversation.last_message_at);
  const actions: NativeMenuAction[] = [
    { id: "rename", title: "Rename", symbol: "pencil" },
    {
      id: "read",
      title: conversation.unread ? "Mark as read" : "Mark as unread",
      symbol: conversation.unread ? "envelope.open" : "envelope.badge",
    },
    { id: "delete", title: "Delete", symbol: "trash", destructive: true },
  ].map((action) => ({
    ...action,
    disabled: action.id !== "read" && actionsDisabled,
  }));
  const row = (showMenu?: () => void) => (
    <SidebarRow
      title={title}
      strong={conversation.unread || conversation.needs_attention}
      icon={
        <ConversationIcon conversation={conversation} selected={selected} />
      }
      meta={meta}
      selected={selected}
      onPress={onPress}
      onLongPress={showMenu}
      accessibilityLabel={[title, status, meta].filter(Boolean).join(", ")}
      accessibilityActions={
        offline ? undefined : actions.filter((action) => !action.disabled)
      }
      onAccessibilityAction={offline ? undefined : onAction}
      testID={`${inbox ? "inbox-" : ""}${conversation.session_id}`}
    />
  );
  // Renaming, marking and deleting need the server.
  if (offline) return row();
  return (
    <NativeContextMenu label={title} actions={actions} onSelect={onAction}>
      {(showMenu) => row(showMenu)}
    </NativeContextMenu>
  );
}

function ConversationIcon({
  conversation,
  selected,
}: {
  conversation: HarnessConversation;
  selected: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  if (conversation.needs_attention) {
    const Icon =
      conversation.attention_kind === "question"
        ? MessageCircleQuestion
        : conversation.attention_kind === "permission"
          ? ShieldAlert
          : CircleAlert;
    return <Icon size={20} color={theme.warning} />;
  }
  if (conversation.status === "busy")
    return <ActivityIndicator size="small" color={theme.mutedText} />;
  return (
    <MessageCircle
      size={20}
      color={
        conversation.unread
          ? theme.primary
          : selected
            ? theme.text
            : theme.mutedText
      }
    />
  );
}

/** Compact, borderless row with a rounded highlight for press and selection. */
export function SidebarRow({
  title,
  icon,
  meta,
  strong,
  selected,
  onPress,
  onLongPress,
  accessibilityLabel,
  accessibilityActions,
  onAccessibilityAction,
  testID,
}: {
  title: string;
  icon: React.ReactNode;
  meta?: string | undefined;
  strong?: boolean | undefined;
  selected?: boolean | undefined;
  onPress: () => void;
  onLongPress?: (() => void) | undefined;
  accessibilityLabel?: string | undefined;
  accessibilityActions?: NativeMenuAction[] | undefined;
  onAccessibilityAction?: ((id: string) => void) | undefined;
  testID?: string | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel ?? title}
      accessibilityState={{ selected: Boolean(selected) }}
      accessibilityActions={accessibilityActions?.map((action) => ({
        name: action.id,
        label: action.title,
      }))}
      onAccessibilityAction={(event) =>
        onAccessibilityAction?.(event.nativeEvent.actionName)
      }
      onPress={onPress}
      // iOS presents the context menu itself; a long press must not also open the chat.
      onLongPress={onLongPress ?? noop}
      delayLongPress={LONG_PRESS_MS}
      // A foreground ripple keeps the selection fill beneath it.
      android_ripple={{ color: theme.controlFill, foreground: true }}
      testID={testID}
      style={({ pressed }) => [
        styles.row,
        (selected === true || (pressed && Platform.OS === "ios")) && {
          backgroundColor: theme.controlFill,
        },
      ]}
    >
      <View style={styles.rowIcon}>{icon}</View>
      <Text
        numberOfLines={1}
        ellipsizeMode="tail"
        style={[
          styles.rowTitle,
          { color: theme.text, fontWeight: strong ? "600" : "400" },
        ]}
      >
        {title}
      </Text>
      {meta ? (
        <Text
          numberOfLines={1}
          style={[styles.rowMeta, { color: theme.subtleText }]}
        >
          {meta}
        </Text>
      ) : null}
    </Pressable>
  );
}

/**
 * What a workspace header shows: whether something runs there, its
 * operation or Offline, and whether a new chat can start. Offline (saved
 * chats only) shows none of it.
 */
function groupState(
  group: WorkspaceConversationGroup<Workspace>,
  offline: boolean,
): { busy: boolean; status: string; startable: boolean } {
  const workspace = group.workspace;
  if (offline || !workspace)
    return {
      busy:
        !offline && group.conversations.some((row) => row.status === "busy"),
      status: offline || group.online ? "" : "Offline",
      startable: false,
    };
  const operating = isOperatingWorkspace(workspace);
  const operation = workspace.active_operation;
  return {
    busy:
      workspace.has_active_session ||
      operating ||
      group.conversations.some((row) => row.status === "busy"),
    status: operation
      ? operation.replaceAll("_", " ")
      : group.online
        ? ""
        : "Offline",
    startable: isWorkspaceReadyForChat(workspace, operating),
  };
}

/** Smaller workspace label that collapses its chats; the pen starts a chat there. */
export function WorkspaceHeader({
  group,
  expanded,
  offline,
  active,
  onToggle,
  onCreate,
}: {
  group: WorkspaceConversationGroup<Workspace>;
  expanded: boolean;
  /** Saved chats only: no states to report and no new chats to start. */
  offline: boolean;
  active: boolean;
  onToggle: () => void;
  onCreate: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { busy, status, startable } = groupState(group, offline);
  const Chevron = expanded ? ChevronDown : ChevronRight;
  return (
    <View style={styles.groupHeader}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={`${expanded ? "Collapse" : "Expand"} workspace ${group.name}`}
        accessibilityState={{ expanded }}
        onPress={onToggle}
        hitSlop={{ top: 6, bottom: 6 }}
        style={({ pressed }) => [
          styles.groupToggle,
          pressed && { opacity: 0.5 },
        ]}
      >
        <Text
          numberOfLines={1}
          style={[
            styles.groupTitle,
            { color: active ? theme.text : theme.mutedText },
          ]}
        >
          {group.name}
        </Text>
        <Chevron size={15} color={theme.subtleText} strokeWidth={2.4} />
        {status ? (
          <Text style={[styles.groupStatus, { color: theme.subtleText }]}>
            {status}
          </Text>
        ) : null}
        {busy ? (
          <ActivityIndicator
            size="small"
            color={theme.subtleText}
            style={styles.groupBusy}
            testID={`workspace-busy-${group.workspaceId}`}
          />
        ) : null}
      </Pressable>
      {offline ? null : (
        <HeaderAction
          label={`New chat in ${group.name}`}
          onPress={onCreate}
          disabled={!startable}
          theme={theme}
        >
          <SquarePen size={17} color={theme.mutedText} />
        </HeaderAction>
      )}
    </View>
  );
}

export function SectionHeader({
  title,
  count,
  trailing,
}: {
  title: string;
  count: number;
  trailing?: React.ReactNode;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.groupHeader}>
      <View style={styles.groupToggle} accessibilityRole="header">
        <Text style={[styles.groupTitle, { color: theme.mutedText }]}>
          {title}
        </Text>
        <View style={[styles.count, { backgroundColor: theme.controlFill }]}>
          <Text style={[styles.countText, { color: theme.mutedText }]}>
            {count}
          </Text>
        </View>
      </View>
      {trailing}
    </View>
  );
}

export function HeaderAction({
  label,
  onPress,
  disabled,
  theme,
  children,
}: React.PropsWithChildren<{
  label: string;
  onPress: () => void;
  disabled?: boolean;
  theme: OpenCuriaTheme;
}>): React.JSX.Element {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      accessibilityState={{ disabled: Boolean(disabled) }}
      disabled={disabled}
      onPress={onPress}
      hitSlop={6}
      android_ripple={{
        color: theme.controlFill,
        borderless: true,
        radius: 18,
      }}
      style={({ pressed }) => [
        styles.headerAction,
        disabled && styles.disabled,
        pressed && Platform.OS === "ios" && { opacity: 0.5 },
      ]}
    >
      {children}
    </Pressable>
  );
}

function attentionLabel(conversation: HarnessConversation): string {
  if (conversation.attention_kind === "question") return "Question waiting";
  if (conversation.attention_kind === "permission")
    return "Permission required";
  if (conversation.attention_kind === "both")
    return "Permission and question waiting";
  return "Action required";
}

const styles = StyleSheet.create({
  row: {
    minHeight: 46,
    marginHorizontal: 8,
    paddingHorizontal: 12,
    borderRadius: 14,
    overflow: "hidden",
    flexDirection: "row",
    alignItems: "center",
    gap: 14,
  },
  rowIcon: {
    width: 24,
    flexShrink: 0,
    alignItems: "center",
    justifyContent: "center",
  },
  rowTitle: {
    flex: 1,
    flexShrink: 1,
    minWidth: 0,
    fontSize: TITLE_SIZE,
    letterSpacing: -0.2,
  },
  rowMeta: { maxWidth: 96, fontSize: 13 },
  groupHeader: {
    flexDirection: "row",
    alignItems: "center",
    marginTop: 18,
    paddingLeft: 20,
    paddingRight: 12,
    minHeight: 36,
  },
  groupToggle: {
    flex: 1,
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    minHeight: 36,
  },
  groupTitle: { flexShrink: 1, fontSize: 14, fontWeight: "600" },
  groupStatus: { marginLeft: 4, fontSize: 12 },
  groupBusy: { marginLeft: 4, transform: [{ scale: 0.75 }] },
  count: {
    marginLeft: 4,
    minWidth: 20,
    height: 20,
    borderRadius: 10,
    paddingHorizontal: 6,
    alignItems: "center",
    justifyContent: "center",
  },
  countText: { fontSize: 12, fontWeight: "600" },
  headerAction: {
    width: 36,
    height: 36,
    alignItems: "center",
    justifyContent: "center",
  },
  disabled: { opacity: 0.35 },
});

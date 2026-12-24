import React, { memo, useMemo } from "react";
import {
  ActivityIndicator,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { KeyboardController } from "react-native-keyboard-controller";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import {
  CalendarClock,
  CheckCheck,
  Layers,
  LayoutGrid,
} from "lucide-react-native";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { Workspace } from "@opencuria/client/types/workspaces";
import {
  countableWorkspaces,
  extractInboxConversations,
  groupConversationsByWorkspace,
  WORKSPACE_CONVERSATION_PAGE_SIZE,
  type WorkspaceConversationGroup,
} from "@opencuria/chat-core/conversationGroups";
import { groupSavedConversations } from "../offline/savedChats";
import { OpenCuriaMark } from "../ui/OpenCuriaMark";
import { Banner } from "../ui/primitives";
import {
  AccountButton,
  NewChatButton,
  SidebarIconButton,
  SidebarSearchField,
} from "../ui/SidebarControls";
import { useTheme } from "../ui/theme";
import {
  conversationMatcher,
  matchingGroups,
  useSidebarState,
  visibleCount,
} from "./sidebarState";
import {
  ConversationRow,
  HeaderAction,
  SectionHeader,
  SidebarRow,
  WorkspaceHeader,
} from "./SidebarRows";

/** Space reserved beneath the list for the floating account and New chat controls. */
const FOOTER_HEIGHT = 72;

export interface WorkspaceSidebarProps {
  workspaces: Workspace[];
  conversations: HarnessConversation[];
  activeWorkspaceId: string | null;
  activeSessionId: string | null;
  /** Server and organization; changing it resets search, paging and collapse. */
  scopeKey: string;
  canCreate: boolean;
  /**
   * The server is unreachable: `conversations` are the chats saved on this
   * device, grouped by workspace whatever its state, without chat actions.
   */
  offline?: boolean | undefined;
  onCreate: () => void;
  /** Starts a chat in the workspace (or opens it while it is unavailable). */
  onWorkspace: (workspace: Workspace) => void;
  onConversation: (conversation: HarnessConversation) => void;
  onConversationAction: (
    conversation: HarnessConversation,
    action: string,
  ) => void;
  /** Opens all workspaces; the row is hidden without it. */
  onAllWorkspaces?: (() => void) | undefined;
  /** Scheduled tasks that have not ended, and whether one is running. */
  scheduledTasks?: { count: number; running: boolean } | undefined;
  onScheduledTasks?: (() => void) | undefined;
  /** Apps agents sent that wait to be installed or updated. */
  pendingApps?: number | undefined;
  onApps?: (() => void) | undefined;
  onMarkAllRead?: (() => void) | undefined;
  /** The signed-in user's name or email, spoken with the Settings control. */
  profileTitle: string;
  /** Up to two letters on the Settings control, e.g. "AL". */
  profileInitials: string;
  onProfile: () => void;
  error?: string | null | undefined;
  onDismissError?: (() => void) | undefined;
  /** The current minute; the rows' relative times are read again with it. */
  minute?: number | undefined;
}

type Group = WorkspaceConversationGroup<Workspace>;
type Sidebar = ReturnType<typeof useSidebarState>;

/** The brand and the search button, or the search field while searching. */
function SidebarHeader({
  sidebar,
  closeSearch,
}: {
  sidebar: Sidebar;
  closeSearch: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  return (
    <View style={[styles.header, { paddingTop: insets.top + 8 }]}>
      {sidebar.searching ? (
        <SidebarSearchField
          value={sidebar.search}
          onChange={sidebar.setSearch}
          onCancel={closeSearch}
          placeholder="Search chats"
          accessibilityLabel="Search workspaces and conversations"
          testID="sidebar-search-field"
        />
      ) : (
        <>
          <View style={styles.brand} accessibilityRole="header">
            <OpenCuriaMark size={30} />
            <Text style={[styles.brandText, { color: theme.text }]}>
              OpenCuria
            </Text>
          </View>
          <SidebarIconButton
            symbol="magnifyingglass"
            label="Search chats"
            onPress={() => {
              sidebar.setSearching(true);
            }}
            testID="sidebar-search"
          />
        </>
      )}
    </View>
  );
}

function scheduledLabel(tasks: WorkspaceSidebarProps["scheduledTasks"]) {
  return [
    "Scheduled tasks",
    tasks?.count ? String(tasks.count) : "",
    tasks?.running ? "Running" : "",
  ]
    .filter(Boolean)
    .join(", ");
}

/** Workspaces, Scheduled tasks and Apps, each where the host offers it. */
function ShortcutRows({
  workspaces,
  onAllWorkspaces,
  scheduledTasks,
  onScheduledTasks,
  pendingApps,
  onApps,
}: Pick<
  WorkspaceSidebarProps,
  | "workspaces"
  | "onAllWorkspaces"
  | "scheduledTasks"
  | "onScheduledTasks"
  | "pendingApps"
  | "onApps"
>): React.JSX.Element {
  const { theme } = useTheme();
  const count = String(countableWorkspaces(workspaces).length);
  return (
    <>
      {onAllWorkspaces ? (
        <SidebarRow
          title="Workspaces"
          icon={<Layers size={20} color={theme.text} />}
          meta={count}
          accessibilityLabel={`All workspaces, ${count}`}
          onPress={onAllWorkspaces}
          testID="all-workspaces"
        />
      ) : null}
      {onScheduledTasks ? (
        <SidebarRow
          title="Scheduled tasks"
          icon={
            scheduledTasks?.running ? (
              <ActivityIndicator size="small" color={theme.mutedText} />
            ) : (
              <CalendarClock size={20} color={theme.text} />
            )
          }
          meta={
            scheduledTasks?.count ? String(scheduledTasks.count) : undefined
          }
          accessibilityLabel={scheduledLabel(scheduledTasks)}
          onPress={onScheduledTasks}
          testID="scheduled-tasks"
        />
      ) : null}
      {onApps ? (
        <SidebarRow
          title="Apps"
          icon={<LayoutGrid size={20} color={theme.text} />}
          meta={pendingApps ? String(pendingApps) : undefined}
          accessibilityLabel={
            pendingApps
              ? `Apps, ${String(pendingApps)} to install or update`
              : "Apps"
          }
          onPress={onApps}
          testID="apps"
        />
      ) : null}
    </>
  );
}

/** One workspace: its header and, unless collapsed, a page of its chats. */
function WorkspaceGroup({
  group,
  rows,
  sidebar,
  active,
  offline,
  onWorkspace,
  renderRow,
}: {
  group: Group;
  rows: HarnessConversation[];
  sidebar: Sidebar;
  active: boolean;
  offline: boolean;
  onWorkspace: (workspace: Workspace) => void;
  renderRow: (row: HarnessConversation) => React.JSX.Element;
}): React.JSX.Element {
  const { theme } = useTheme();
  const expanded = !sidebar.collapsed[group.workspaceId];
  const count = visibleCount(sidebar.visibleCounts, group.workspaceId);
  const next = Math.min(WORKSPACE_CONVERSATION_PAGE_SIZE, rows.length - count);
  return (
    <View testID={`section-${group.workspaceId}`}>
      <WorkspaceHeader
        group={group}
        expanded={expanded}
        offline={offline}
        active={active}
        onToggle={() => {
          sidebar.toggle(group.workspaceId, expanded);
        }}
        onCreate={() => {
          if (group.workspace) onWorkspace(group.workspace);
        }}
      />
      {expanded ? (
        <>
          {rows.slice(0, count).map(renderRow)}
          {!rows.length ? (
            <Text style={[styles.empty, { color: theme.subtleText }]}>
              No chats yet
            </Text>
          ) : null}
          {next > 0 ? (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Show ${String(next)} more ${next === 1 ? "chat" : "chats"} in ${group.name}`}
              onPress={() => {
                sidebar.showMore(group.workspaceId);
              }}
              style={({ pressed }) => [
                styles.more,
                pressed && { opacity: 0.5 },
              ]}
            >
              <Text style={[styles.moreText, { color: theme.mutedText }]}>
                Show {next} more
              </Text>
            </Pressable>
          ) : null}
        </>
      ) : null}
    </View>
  );
}

/** Settings and New chat, floating above the end of the list. */
function SidebarFooter({
  profileTitle,
  profileInitials,
  onProfile,
  onCreate,
  canCreate,
}: Pick<
  WorkspaceSidebarProps,
  "profileTitle" | "profileInitials" | "onProfile" | "onCreate" | "canCreate"
>): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  return (
    <View
      pointerEvents="box-none"
      style={[
        styles.footer,
        {
          paddingBottom: Math.max(insets.bottom, 12),
          experimental_backgroundImage: `linear-gradient(to bottom, ${theme.sidebar}00 0%, ${theme.sidebar} 45%)`,
        },
      ]}
    >
      <AccountButton
        initials={profileInitials}
        label={`Settings, ${profileTitle}`}
        onPress={onProfile}
        testID="drawer-profile"
      />
      <NewChatButton
        onPress={onCreate}
        disabled={!canCreate}
        testID="drawer-new-chat"
      />
    </View>
  );
}

/** Unread chats of running workspaces (none offline) and Mark all as read. */
function useInbox(
  props: Pick<
    WorkspaceSidebarProps,
    "workspaces" | "conversations" | "offline" | "onMarkAllRead"
  >,
  query: string,
) {
  const { workspaces, conversations, offline, onMarkAllRead } = props;
  const running = new Set(
    workspaces
      .filter((item) => item.status === "running")
      .map((item) => item.id),
  );
  // Offline there is nothing new to read.
  const inbox = offline
    ? []
    : extractInboxConversations(conversations, running).filter(
        conversationMatcher(query),
      );
  const unread = conversations.some(
    (row) => row.unread && running.has(row.workspace_id),
  );
  return { inbox, markAllRead: unread ? onMarkAllRead : undefined };
}

function InboxSection({
  inbox,
  markAllRead,
  renderRow,
}: {
  inbox: HarnessConversation[];
  markAllRead: (() => void) | undefined;
  renderRow: (row: HarnessConversation) => React.JSX.Element;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (!inbox.length) return null;
  return (
    <View testID="section-inbox">
      <SectionHeader
        title="Inbox"
        count={inbox.length}
        trailing={
          markAllRead ? (
            <HeaderAction
              label="Mark all as read"
              onPress={markAllRead}
              theme={theme}
            >
              <CheckCheck size={18} color={theme.mutedText} />
            </HeaderAction>
          ) : null
        }
      />
      {inbox.map(renderRow)}
    </View>
  );
}

function ErrorNotice({
  error,
  onDismiss,
}: {
  error: string | null | undefined;
  onDismiss: (() => void) | undefined;
}): React.JSX.Element | null {
  if (!error) return null;
  return (
    <View style={styles.notice}>
      <Banner tone="error" message={error} onDismiss={onDismiss} />
    </View>
  );
}

/** Why the list shows no chats: none at all, or none matching the search. */
function listNote({
  offline,
  noGroups,
  noMatches,
}: {
  offline: boolean;
  noGroups: boolean;
  noMatches: boolean;
}): string[] {
  return [
    noGroups ? (offline ? "No saved chats" : "No running workspaces") : "",
    noMatches ? "No matching chats" : "",
  ].filter(Boolean);
}

function ListNote({ note }: { note: string[] }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <>
      {note.map((text) => (
        <Text
          key={text}
          style={[styles.placeholder, { color: theme.subtleText }]}
        >
          {text}
        </Text>
      ))}
    </>
  );
}

/** Workspaces whose chats cannot change while an operation or fix is pending. */
function lockedWorkspaces(workspaces: Workspace[]): Set<string> {
  return new Set(
    workspaces
      .filter(
        (item) => Boolean(item.active_operation) || item.intervention_required,
      )
      .map((item) => item.id),
  );
}

/** Draws a chat row; opening it closes the search first. */
function rowRenderer(
  sidebar: Pick<
    WorkspaceSidebarProps,
    | "workspaces"
    | "offline"
    | "activeSessionId"
    | "onConversation"
    | "onConversationAction"
  >,
  closeSearch: () => void,
): (row: HarnessConversation, inboxRow?: boolean) => React.JSX.Element {
  const { activeSessionId, onConversation, onConversationAction } = sidebar;
  const locked = lockedWorkspaces(sidebar.workspaces);
  const offline = sidebar.offline ?? false;
  return function conversationRow(row, inboxRow = false) {
    return (
      <ConversationRow
        key={`${inboxRow ? "inbox-" : ""}${row.session_id}`}
        conversation={row}
        inbox={inboxRow}
        selected={row.session_id === activeSessionId}
        actionsDisabled={locked.has(row.workspace_id)}
        offline={offline}
        onPress={() => {
          closeSearch();
          onConversation(row);
        }}
        onAction={(action) => {
          onConversationAction(row, action);
        }}
      />
    );
  };
}

/**
 * Sidebar in the style of the Claude app: brand and search on top, compact
 * icon rows, chats grouped by workspace as in the webapp, and floating account
 * and New chat controls. Long-press a chat for its native context menu.
 *
 * It stays mounted while its drawer is closed and is the largest part of the
 * screen, so it renders only when what it shows changes: pass it stable
 * handlers (`useStableHandlers`).
 */
export const WorkspaceSidebar = memo(function WorkspaceSidebar(
  props: WorkspaceSidebarProps,
): React.JSX.Element {
  const { workspaces, conversations, activeSessionId } = props;
  const offline = props.offline ?? false;
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const groups = useMemo(
    () =>
      offline
        ? groupSavedConversations(workspaces, conversations)
        : groupConversationsByWorkspace(workspaces, conversations),
    [offline, workspaces, conversations],
  );
  const sidebar = useSidebarState(props.scopeKey, groups, activeSessionId);
  const query = sidebar.search.trim().toLowerCase();
  const { inbox, markAllRead } = useInbox(props, query);
  const visibleGroups = matchingGroups(groups, query);
  const closeSearch = () => {
    // Close the keyboard first; Android would hand focus to the chat composer.
    void KeyboardController.dismiss().catch(() => undefined);
    sidebar.closeSearch();
  };
  const conversationRow = rowRenderer(props, closeSearch);

  return (
    <View
      style={[styles.root, { backgroundColor: theme.sidebar }]}
      testID="workspace-conversation-list"
    >
      <SidebarHeader sidebar={sidebar} closeSearch={closeSearch} />
      <ScrollView
        style={styles.root}
        contentContainerStyle={{
          paddingBottom: FOOTER_HEIGHT + insets.bottom + 16,
        }}
        keyboardShouldPersistTaps="handled"
        keyboardDismissMode="on-drag"
        showsVerticalScrollIndicator={false}
      >
        <ErrorNotice error={props.error} onDismiss={props.onDismissError} />
        <ShortcutRows {...props} />
        <InboxSection
          inbox={inbox}
          markAllRead={markAllRead}
          renderRow={(row) => conversationRow(row, true)}
        />
        <ListNote
          note={listNote({
            offline,
            noGroups: !groups.length,
            noMatches: Boolean(query) && !inbox.length && !visibleGroups.length,
          })}
        />
        {visibleGroups.map(({ group, rows }) => (
          <WorkspaceGroup
            key={group.workspaceId}
            group={group}
            rows={rows}
            sidebar={sidebar}
            active={props.activeWorkspaceId === group.workspaceId}
            offline={offline}
            onWorkspace={props.onWorkspace}
            renderRow={(row) => conversationRow(row)}
          />
        ))}
      </ScrollView>
      <SidebarFooter {...props} />
    </View>
  );
});

const styles = StyleSheet.create({
  root: { flex: 1 },
  header: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    minHeight: 52,
    paddingHorizontal: 18,
    paddingBottom: 14,
  },
  brand: { flex: 1, flexDirection: "row", alignItems: "center", gap: 10 },
  brandText: { fontSize: 26, fontWeight: "700", letterSpacing: -0.4 },
  notice: { paddingHorizontal: 12, paddingBottom: 8 },
  placeholder: { paddingHorizontal: 20, paddingTop: 22, fontSize: 15 },
  empty: {
    minHeight: 36,
    paddingLeft: 58,
    fontSize: 15,
    lineHeight: 36,
  },
  more: { minHeight: 40, justifyContent: "center", paddingLeft: 58 },
  moreText: { fontSize: 15 },
  footer: {
    position: "absolute",
    left: 0,
    right: 0,
    bottom: 0,
    paddingTop: 28,
    paddingHorizontal: 16,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 12,
  },
});

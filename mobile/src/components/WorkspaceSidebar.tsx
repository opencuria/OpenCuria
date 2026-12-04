import React, { useEffect, useMemo, useState } from "react";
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
}

/**
 * Sidebar in the style of the Claude app: brand and search on top, compact
 * icon rows, chats grouped by workspace as in the webapp, and floating account
 * and New chat controls. Long-press a chat for its native context menu.
 */
export function WorkspaceSidebar({
  workspaces,
  conversations,
  activeWorkspaceId,
  activeSessionId,
  scopeKey,
  canCreate,
  offline = false,
  onCreate,
  onWorkspace,
  onConversation,
  onConversationAction,
  onAllWorkspaces,
  scheduledTasks,
  onScheduledTasks,
  pendingApps,
  onApps,
  onMarkAllRead,
  profileTitle,
  profileInitials,
  onProfile,
  error,
  onDismissError,
}: WorkspaceSidebarProps): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const [searching, setSearching] = useState(false);
  const [search, setSearch] = useState("");
  const [visibleCounts, setVisibleCounts] = useState<Record<string, number>>(
    {},
  );
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const groups = useMemo(
    () =>
      offline
        ? groupSavedConversations(workspaces, conversations)
        : groupConversationsByWorkspace(workspaces, conversations),
    [offline, workspaces, conversations],
  );
  useEffect(() => {
    setSearching(false);
    setSearch("");
    setVisibleCounts({});
    setCollapsed({});
  }, [scopeKey]);
  useEffect(() => {
    for (const group of groups) {
      const index = group.conversations.findIndex(
        (row) => row.session_id === activeSessionId,
      );
      if (index < 0) continue;
      const count =
        Math.ceil((index + 1) / WORKSPACE_CONVERSATION_PAGE_SIZE) *
        WORKSPACE_CONVERSATION_PAGE_SIZE;
      setVisibleCounts((current) =>
        (current[group.workspaceId] ?? WORKSPACE_CONVERSATION_PAGE_SIZE) >=
        count
          ? current
          : { ...current, [group.workspaceId]: count },
      );
    }
  }, [groups, activeSessionId]);

  const query = search.trim().toLowerCase();
  const matches = (row: HarnessConversation) =>
    `${row.title} ${row.workspace_name}`.toLowerCase().includes(query);
  const mutationsDisabled = (id: string) => {
    const item = workspaces.find((workspace) => workspace.id === id);
    return Boolean(item?.active_operation || item?.intervention_required);
  };
  const running = new Set(
    workspaces
      .filter((item) => item.status === "running")
      .map((item) => item.id),
  );
  // Offline there is nothing new to read.
  const inbox = offline
    ? []
    : extractInboxConversations(conversations, running).filter(matches);
  const canMarkAllRead = Boolean(
    onMarkAllRead &&
    conversations.some((row) => row.unread && running.has(row.workspace_id)),
  );
  const visibleGroups = groups.flatMap((group) => {
    const rows = group.conversations.filter(matches);
    return query && !rows.length && !group.name.toLowerCase().includes(query)
      ? []
      : [{ group, rows }];
  });
  const closeSearch = () => {
    // Close the keyboard first; Android would hand focus to the chat composer.
    void KeyboardController.dismiss().catch(() => undefined);
    setSearching(false);
    setSearch("");
  };
  const conversationRow = (row: HarnessConversation, inboxRow = false) => (
    <ConversationRow
      key={`${inboxRow ? "inbox-" : ""}${row.session_id}`}
      conversation={row}
      inbox={inboxRow}
      selected={row.session_id === activeSessionId}
      actionsDisabled={mutationsDisabled(row.workspace_id)}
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

  return (
    <View
      style={[styles.root, { backgroundColor: theme.sidebar }]}
      testID="workspace-conversation-list"
    >
      <View style={[styles.header, { paddingTop: insets.top + 8 }]}>
        {searching ? (
          <SidebarSearchField
            value={search}
            onChange={setSearch}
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
                setSearching(true);
              }}
              testID="sidebar-search"
            />
          </>
        )}
      </View>

      <ScrollView
        style={styles.root}
        contentContainerStyle={{
          paddingBottom: FOOTER_HEIGHT + insets.bottom + 16,
        }}
        keyboardShouldPersistTaps="handled"
        keyboardDismissMode="on-drag"
        showsVerticalScrollIndicator={false}
      >
        {error ? (
          <View style={styles.notice}>
            <Banner tone="error" message={error} onDismiss={onDismissError} />
          </View>
        ) : null}
        {onAllWorkspaces ? (
          <SidebarRow
            title="Workspaces"
            icon={<Layers size={20} color={theme.text} />}
            meta={String(countableWorkspaces(workspaces).length)}
            accessibilityLabel={`All workspaces, ${String(countableWorkspaces(workspaces).length)}`}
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
            accessibilityLabel={[
              "Scheduled tasks",
              scheduledTasks?.count ? String(scheduledTasks.count) : "",
              scheduledTasks?.running ? "Running" : "",
            ]
              .filter(Boolean)
              .join(", ")}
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

        {inbox.length ? (
          <View testID="section-inbox">
            <SectionHeader
              title="Inbox"
              count={inbox.length}
              trailing={
                canMarkAllRead ? (
                  <HeaderAction
                    label="Mark all as read"
                    onPress={onMarkAllRead!}
                    theme={theme}
                  >
                    <CheckCheck size={18} color={theme.mutedText} />
                  </HeaderAction>
                ) : null
              }
            />
            {inbox.map((row) => conversationRow(row, true))}
          </View>
        ) : null}

        {!groups.length ? (
          <Text style={[styles.placeholder, { color: theme.subtleText }]}>
            {offline ? "No saved chats" : "No running workspaces"}
          </Text>
        ) : null}
        {query && !inbox.length && !visibleGroups.length ? (
          <Text style={[styles.placeholder, { color: theme.subtleText }]}>
            No matching chats
          </Text>
        ) : null}
        {visibleGroups.map(({ group, rows }) => {
          const expanded = !collapsed[group.workspaceId];
          const count =
            visibleCounts[group.workspaceId] ??
            WORKSPACE_CONVERSATION_PAGE_SIZE;
          const next = Math.min(
            WORKSPACE_CONVERSATION_PAGE_SIZE,
            rows.length - count,
          );
          return (
            <View
              key={group.workspaceId}
              testID={`section-${group.workspaceId}`}
            >
              <WorkspaceHeader
                group={group}
                expanded={expanded}
                offline={offline}
                active={activeWorkspaceId === group.workspaceId}
                onToggle={() => {
                  setCollapsed((current) => ({
                    ...current,
                    [group.workspaceId]: expanded,
                  }));
                }}
                onCreate={() => {
                  if (group.workspace) onWorkspace(group.workspace);
                }}
              />
              {expanded ? (
                <>
                  {rows.slice(0, count).map((row) => conversationRow(row))}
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
                        setVisibleCounts((current) => ({
                          ...current,
                          [group.workspaceId]:
                            count + WORKSPACE_CONVERSATION_PAGE_SIZE,
                        }));
                      }}
                      style={({ pressed }) => [
                        styles.more,
                        pressed && { opacity: 0.5 },
                      ]}
                    >
                      <Text
                        style={[styles.moreText, { color: theme.mutedText }]}
                      >
                        Show {next} more
                      </Text>
                    </Pressable>
                  ) : null}
                </>
              ) : null}
            </View>
          );
        })}
      </ScrollView>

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
    </View>
  );
}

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

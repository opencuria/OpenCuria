/** State of the workspace sidebar: search, paging and collapsed groups. */
import { useState } from "react";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import {
  WORKSPACE_CONVERSATION_PAGE_SIZE,
  type WorkspaceConversationGroup,
} from "@opencuria/chat-core/conversationGroups";
import type { Workspace } from "@opencuria/client/types/workspaces";

type Group = WorkspaceConversationGroup<Workspace>;
type Counts = Record<string, number>;

/** How many chats of a group are shown. */
export function visibleCount(counts: Counts, workspaceId: string): number {
  return counts[workspaceId] ?? WORKSPACE_CONVERSATION_PAGE_SIZE;
}

/** Counts that also show the page holding the open chat. */
function withActivePage(
  counts: Counts,
  groups: Group[],
  activeSessionId: string | null,
): Counts {
  let next = counts;
  for (const group of groups) {
    const index = group.conversations.findIndex(
      (row) => row.session_id === activeSessionId,
    );
    if (index < 0) continue;
    const count =
      Math.ceil((index + 1) / WORKSPACE_CONVERSATION_PAGE_SIZE) *
      WORKSPACE_CONVERSATION_PAGE_SIZE;
    if (visibleCount(next, group.workspaceId) < count)
      next = { ...next, [group.workspaceId]: count };
  }
  return next;
}

interface SidebarState {
  scopeKey: string;
  groups: Group[];
  activeSessionId: string | null;
  searching: boolean;
  search: string;
  visibleCounts: Counts;
  collapsed: Record<string, boolean>;
}

function initialState(
  scopeKey: string,
  groups: Group[],
  activeSessionId: string | null,
): SidebarState {
  return {
    scopeKey,
    groups,
    activeSessionId,
    searching: false,
    search: "",
    visibleCounts: withActivePage({}, groups, activeSessionId),
    collapsed: {},
  };
}

/**
 * Search, paging and collapse of the sidebar. A new server or organization
 * (`scopeKey`) starts over; the open chat's page is always shown.
 */
export function useSidebarState(
  scopeKey: string,
  groups: Group[],
  activeSessionId: string | null,
) {
  const [state, setState] = useState(() =>
    initialState(scopeKey, groups, activeSessionId),
  );
  if (state.scopeKey !== scopeKey)
    setState(initialState(scopeKey, groups, activeSessionId));
  else if (state.groups !== groups || state.activeSessionId !== activeSessionId)
    setState({
      ...state,
      groups,
      activeSessionId,
      visibleCounts: withActivePage(
        state.visibleCounts,
        groups,
        activeSessionId,
      ),
    });
  const update = (next: Partial<SidebarState>) => {
    setState((current) => ({ ...current, ...next }));
  };
  return {
    searching: state.searching,
    search: state.search,
    visibleCounts: state.visibleCounts,
    collapsed: state.collapsed,
    setSearching: (searching: boolean) => {
      update({ searching });
    },
    setSearch: (search: string) => {
      update({ search });
    },
    closeSearch: () => {
      update({ searching: false, search: "" });
    },
    toggle: (workspaceId: string, collapse: boolean) => {
      setState((current) => ({
        ...current,
        collapsed: { ...current.collapsed, [workspaceId]: collapse },
      }));
    },
    showMore: (workspaceId: string) => {
      setState((current) => ({
        ...current,
        visibleCounts: {
          ...current.visibleCounts,
          [workspaceId]:
            visibleCount(current.visibleCounts, workspaceId) +
            WORKSPACE_CONVERSATION_PAGE_SIZE,
        },
      }));
    },
  };
}

/** The groups and chats that match a search; empty groups go unless named. */
export function matchingGroups(
  groups: Group[],
  query: string,
): { group: Group; rows: HarnessConversation[] }[] {
  const matches = conversationMatcher(query);
  return groups.flatMap((group) => {
    const rows = group.conversations.filter(matches);
    return query && !rows.length && !group.name.toLowerCase().includes(query)
      ? []
      : [{ group, rows }];
  });
}

/** Whether a chat's title or workspace contains the (lowercased) query. */
export function conversationMatcher(query: string) {
  return (row: HarnessConversation) =>
    `${row.title} ${row.workspace_name}`.toLowerCase().includes(query);
}

import type { HarnessConversation } from "@opencuria/chat-core/harness";
import { workspaceAllows } from "@opencuria/chat-core/workspaceAccess";
import { isWorkspaceReadyForChat } from "@opencuria/chat-core/workspaceReadiness";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { SavedChat, SavedOverview } from "../offline/offlineStore";
import { savedConversations } from "../offline/savedChats";
import type { NavigationTarget } from "./chatNavigator";

const HIDDEN_WORKSPACE_STATES = new Set([
  "removed",
  "deleted",
  "deleting",
  "pending_deletion",
]);

/** A workspace whose chats the user may use: their own or shared for use. */
function isUsable(workspace: Workspace): boolean {
  return workspaceAllows(workspace, "use");
}

/**
 * A workspace the chat lists show: one the user may chat in, not removed or
 * on its way out. Mobile has no previews, so previews-only shares are not.
 */
export function isListed(workspace: Workspace): boolean {
  return !HIDDEN_WORKSPACE_STATES.has(workspace.status) && isUsable(workspace);
}

/** A workspace whose chats can take a new message. */
export function isChatReady(workspace: Workspace): boolean {
  return isWorkspaceReadyForChat(
    workspace,
    Boolean(workspace.active_operation ?? workspace.intervention_required),
  );
}

/** The chat only stays in this workspace (the app companion's). */
export interface ChatLock {
  lockedWorkspaceId: string | null;
  /** With a lock: the chat to open first, else the workspace's newest. */
  initialSessionId: string | null | undefined;
}

/**
 * The workspace to show after the lists loaded: the locked one while it is
 * listed, else the one shown (while it exists) or a usable one.
 */
export function nextWorkspace(
  workspaces: Workspace[],
  shown: string | null,
  locked: string | null,
): Workspace | null {
  if (locked)
    return (
      workspaces.find((item) => item.id === locked && isListed(item)) ?? null
    );
  return (
    workspaces.find((item) => item.id === shown && isUsable(item)) ??
    workspaces.find((item) => isChatReady(item) && !item.has_active_session) ??
    workspaces.find(isListed) ??
    null
  );
}

/** A locked chat opens the chat asked for, else the workspace's newest one. */
function lockedSession(
  rows: HarnessConversation[],
  workspaceId: string,
  initialSessionId: string | null | undefined,
): string | undefined {
  const workspaceRows = rows
    .filter((row) => row.workspace_id === workspaceId)
    .sort((a, b) => b.last_message_at.localeCompare(a.last_message_at));
  return (
    workspaceRows.find((row) => row.session_id === initialSessionId)
      ?.session_id ?? workspaceRows[0]?.session_id
  );
}

/** Where a workspace shown on its own opens: a chat or a new chat. */
export function firstTarget(
  workspace: Workspace,
  rows: HarnessConversation[],
  lock: ChatLock,
): NavigationTarget {
  const sessionId = lock.lockedWorkspaceId
    ? lockedSession(rows, workspace.id, lock.initialSessionId)
    : undefined;
  return sessionId
    ? { workspaceId: workspace.id, sessionId }
    : { workspaceId: workspace.id, newChat: isChatReady(workspace) };
}

/** The chat opened last on this device (in the locked workspace). */
export function latestSavedChat(
  chats: SavedChat[],
  locked: string | null,
): SavedChat | undefined {
  return chats.find(
    (chat) => chat.conversation && (!locked || chat.workspaceId === locked),
  );
}

/**
 * The saved chat list: each row as fresh as the saved overview has it,
 * newest first.
 */
export function savedChatRows(
  chats: SavedChat[],
  overview: SavedOverview | null,
): HarnessConversation[] {
  const fresher = new Map(
    (overview?.conversations ?? []).map((row) => [row.session_id, row]),
  );
  return savedConversations(
    chats.map((chat) => ({
      ...chat,
      conversation: chat.conversation
        ? (fresher.get(chat.sessionId) ?? chat.conversation)
        : null,
    })),
  );
}

/**
 * The workspaces whose realtime events the lists follow: only the locked
 * one while it is listed, else every listed workspace. The server sends no
 * events of workspaces shared for previews only.
 */
export function workspaceScopeKey(
  workspaces: Workspace[],
  locked: string | null,
): string {
  const usable = workspaces.filter(isUsable);
  if (locked) return usable.some((item) => item.id === locked) ? locked : "";
  return usable
    .map((item) => item.id)
    .sort()
    .join("\0");
}

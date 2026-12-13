/** The chat's menu in the header and the actions of chat list rows. */
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { NativeMenuAction } from "../ui/NativeMenu";
import type { WorkspaceChat } from "../workspaceChat/useWorkspaceChat";

/** What the chat menu reads of the workspace chat and asks it to do. */
type ChatMenuHost = Pick<
  WorkspaceChat,
  | "offline"
  | "subagent"
  | "isTransitioning"
  | "workspace"
  | "draft"
  | "activeConversation"
  | "actionBusy"
  | "openSheet"
  | "openRelatedChat"
  | "rename"
  | "confirmDelete"
> & { chat: Pick<WorkspaceChat["chat"], "activeSession"> };

/** What a chat list row's actions ask the workspace chat to do. */
type ConversationRowHost = Pick<
  WorkspaceChat,
  "rename" | "markConversation" | "confirmDelete"
>;

const SWITCH_WORKSPACE: NativeMenuAction = {
  id: "workspace",
  title: "Switch workspace",
  symbol: "square.stack.3d.up",
};

/** A subagent's chat: its tools, the way back to the main chat, switching. */
function subagentMenu(
  rootId: string | null,
  toolsAvailable: boolean,
): NativeMenuAction[] {
  return [
    // The subagent header has no tools button of its own.
    {
      id: "tools",
      title: "Git, Desktop, Terminal & Files",
      symbol: "arrow.triangle.branch",
      disabled: !toolsAvailable,
    },
    ...(rootId
      ? [
          {
            id: "root",
            title: "Back to main chat",
            symbol: "arrow.uturn.backward",
          },
        ]
      : []),
    SWITCH_WORKSPACE,
  ];
}

/** A main chat: switch workspace, rename, schedule and delete where possible. */
function mainChatMenu(chat: ChatMenuHost): NativeMenuAction[] {
  const busy = chat.isTransitioning;
  const actions: NativeMenuAction[] = [SWITCH_WORKSPACE];
  if (chat.chat.activeSession)
    actions.push({
      id: "rename",
      title: "Rename chat",
      symbol: "pencil",
      disabled: busy,
    });
  if (chat.workspace)
    actions.push({
      id: "schedule",
      title: chat.draft.trim() ? "Schedule this prompt" : "New scheduled task",
      symbol: "calendar.badge.clock",
    });
  if (chat.activeConversation)
    actions.push({
      id: "delete",
      title: "Delete chat",
      symbol: "trash",
      destructive: true,
      disabled: busy || chat.actionBusy,
    });
  return actions;
}

/** The menu of the open chat; offline there is nothing to change. */
export function chatMenuActions(
  chat: ChatMenuHost,
  toolsAvailable: boolean,
): NativeMenuAction[] {
  if (chat.offline) return [];
  const { subagent } = chat;
  return subagent
    ? subagentMenu(subagent.rootId, toolsAvailable)
    : mainChatMenu(chat);
}

/** Runs a chat menu action. */
export function runChatMenuAction(chat: ChatMenuHost, id: string): void {
  const { subagent } = chat;
  const session = chat.chat.activeSession;
  const conversation = chat.activeConversation;
  const actions: Record<string, () => void> = {
    workspace: () => {
      chat.openSheet("workspaces");
    },
    tools: () => {
      chat.openSheet("tools");
    },
    schedule: () => {
      chat.openSheet("schedule-prompt");
    },
    root: () => {
      if (subagent?.rootId) chat.openRelatedChat(subagent.rootId);
    },
    rename: () => {
      if (session) chat.rename(session);
    },
    delete: () => {
      if (conversation) chat.confirmDelete(conversation);
    },
  };
  if (Object.hasOwn(actions, id)) actions[id]?.();
}

/** Runs an action of a chat list row: rename, mark read, or delete. */
export function conversationRowAction(chat: ConversationRowHost) {
  return (row: HarnessConversation, action: string): void => {
    if (action === "rename") chat.rename(row);
    else if (action === "read") void chat.markConversation(row);
    else chat.confirmDelete(row);
  };
}

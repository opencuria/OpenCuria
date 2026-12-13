import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { ComposerAttachment } from "../platform/pickers";
import type { DraftFollowRule } from "../state/useChatDraft";
import type {
  ChatNavigationRequest,
  ChatNavigator,
  NavigationTarget,
} from "./chatNavigator";
import { isChatReady } from "./workspaceSelection";

/** What the navigation actions change besides the navigator. */
export interface NavigationActionInput {
  navigator: ChatNavigator;
  /** The workspace on screen. */
  workspaceId: string | null;
  workspaces: Workspace[];
  workspace: Workspace | null;
  ready: boolean;
  followDraft: (rule: DraftFollowRule | null) => () => void;
  /** Ends a prompt edit (the next chat shows its own draft). */
  endEdit: () => void;
  setAttachments: (files: ComposerAttachment[]) => void;
  setSheet: (sheet: string | null) => void;
  setSkillIds: (ids: string[]) => void;
  setError: (error: string | null) => void;
  /** The next workspace change keeps the new chat's model choice. */
  carrySelection: () => void;
  /** A navigation starts without a notification target. */
  onNavigationRequest: (request: ChatNavigationRequest) => void;
}

/** Where a request in a workspace goes: a chat, a new chat or the list. */
export type NavigationOptions = Omit<NavigationTarget, "workspaceId">;

/** Opening chats, workspaces and new chats from the lists and menus. */
export function chatNavigationActions(input: NavigationActionInput) {
  const { navigator, workspaceId, setAttachments, setSheet, setSkillIds } =
    input;
  const { setError } = input;
  const requestNavigation = (
    target: string,
    options: NavigationOptions = {},
  ) => {
    // The chat opened next shows its own draft.
    input.followDraft(null);
    input.endEdit();
    input.onNavigationRequest(
      navigator.request({ workspaceId: target, ...options }),
    );
  };
  const openWorkspace = (chosen: Workspace) => {
    setError(null);
    requestNavigation(chosen.id, { newChat: isChatReady(chosen) });
  };
  return {
    requestNavigation,
    openWorkspace,
    /** Opens a chat of the lists; screens check that its workspace exists. */
    openConversation: (row: HarnessConversation) => {
      setAttachments([]);
      setSheet(null);
      requestNavigation(row.workspace_id, { sessionId: row.session_id });
    },
    chooseWorkspace: (chosen: Workspace) => {
      setAttachments([]);
      setSkillIds([]);
      setSheet(null);
      openWorkspace(chosen);
    },
    /** A new chat keeps its draft, attachments, skills and model in another workspace. */
    moveNewChat: (id: string) => {
      const chosen = input.workspaces.find((item) => item.id === id);
      if (!chosen || chosen.id === workspaceId) return;
      input.carrySelection();
      openWorkspace(chosen);
      input.followDraft(
        (from, to) =>
          !from.sessionId && !to.sessionId && to.workspaceId === chosen.id,
      );
    },
    newChat: () => {
      if (!input.workspace || !input.ready) return;
      setAttachments([]);
      setSkillIds([]);
      setError(null);
      setSheet(null);
      requestNavigation(input.workspace.id, { newChat: true });
    },
    openRelatedChat: (sessionId: string) => {
      if (workspaceId) requestNavigation(workspaceId, { sessionId });
    },
  };
}

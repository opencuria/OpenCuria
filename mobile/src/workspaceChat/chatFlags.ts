import type { HarnessId } from "@opencuria/chat-core/harness";
import { isNewChatModelMissing } from "@opencuria/chat-core/harnessModels";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { ChatControllerSnapshot } from "../state/chat/chatSnapshot";
import type { NavigationState } from "./chatNavigator";
import { HIDDEN_WORKSPACE_STATES, isChatReady } from "./workspaceSelection";

/** What the chat screen's flags are derived from. */
export interface ChatFlagInput {
  chat: ChatControllerSnapshot;
  navigation: NavigationState;
  offline: boolean;
  workspaces: Workspace[];
  workspace: Workspace | null;
  lockedWorkspaceId: string | null;
  loading: boolean;
  workspacesError: string | null;
  harness: HarnessId;
  model: string;
}

/** The latest navigation completed and its chat is on screen. */
function isNavigationReady({ chat, navigation }: ChatFlagInput): boolean {
  const { workspaceId, navigation: request, completedRevision } = navigation;
  if (!workspaceId || request?.workspaceId !== workspaceId) return false;
  return (
    request.revision === completedRevision &&
    chat.workspaceId === workspaceId &&
    !chat.loading
  );
}

/** No usable workspace yet: the empty chat shows the first-run guide. */
function needsSetup(input: ChatFlagInput): boolean {
  if (input.lockedWorkspaceId || input.offline || input.loading) return false;
  return (
    !input.workspacesError &&
    input.workspaces.every((item) => HIDDEN_WORKSPACE_STATES.has(item.status))
  );
}

/** The workspace runs and takes chat messages (never offline). */
function isReady({ offline, workspace }: ChatFlagInput): boolean {
  return !offline && workspace !== null && isChatReady(workspace);
}

/** An operation or an intervention keeps the workspace busy. */
function isTransitioning({ workspace }: ChatFlagInput): boolean {
  return Boolean(
    workspace?.active_operation ?? workspace?.intervention_required,
  );
}

/** A new chat cannot start without a model; the server would refuse it. */
function missingModel(input: ChatFlagInput): boolean {
  if (input.offline || input.chat.activeSessionId) return false;
  return isNewChatModelMissing(input.harness, input.model);
}

/** What the chat screen can do right now. */
export function chatFlags(input: ChatFlagInput) {
  const navigationReady = isNavigationReady(input);
  const ready = isReady(input);
  const activeIsSubtask = Boolean(input.chat.activeSession?.parent_id);
  return {
    navigationReady,
    ready,
    isTransitioning: isTransitioning(input),
    activeIsSubtask,
    /** The chat cannot take a message, as opposed to one being on its way. */
    chatUnavailable: !navigationReady || !ready || activeIsSubtask,
    missingModel: missingModel(input),
    needsSetup: needsSetup(input),
    /** The agent is working: a message goes into its running turn. */
    steering:
      navigationReady &&
      !activeIsSubtask &&
      input.chat.activeSession?.status === "busy",
  };
}

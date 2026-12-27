/** Hooks and derived state of the main screen. */
import { useEffect, useMemo } from "react";
import { AppState } from "react-native";
import { KeyboardController } from "react-native-keyboard-controller";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import { workspaceAllows } from "@opencuria/chat-core/workspaceAccess";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { useNotifications } from "../notifications/NotificationContext";
import { setViewedNotificationSession } from "../notifications/native";
import type { NotificationTarget } from "../notifications/target";
import type { AgentCatalog } from "../scheduledTasks/scheduledTaskForm";
import { errorMessage } from "@opencuria/client/failures";
import { releaseGitControllers } from "../tools/git/gitController";
import {
  leaveTerminalSessions,
  releaseTerminalSessions,
} from "../tools/terminal/terminalSession";
import { showToast } from "../ui/toast";
import { useLatest } from "../ui/useLatest";
import { useAppsWidgetRequests } from "../widgets/AppsWidgetProvider";
import { isListed } from "../workspaceChat/workspaceSelection";
import type { WorkspaceChat } from "../workspaceChat/useWorkspaceChat";
import { workspacePickerActions } from "../workspaces/workspacePresentation";

/** What opening a notification's chat reads and changes of the workspace chat. */
type NotificationChatHost = Pick<
  WorkspaceChat,
  | "client"
  | "loading"
  | "offline"
  | "navigationRevision"
  | "setWorkspaces"
  | "setSheet"
  | "setAttachments"
  | "requestNavigation"
  | "setError"
> & {
  session: Pick<NonNullable<WorkspaceChat["session"]>, "organizationId"> | null;
};

/** What the sidebar's and scheduled runs' actions use of the workspace chat. */
type MainActionsHost = Pick<
  WorkspaceChat,
  | "client"
  | "workspaces"
  | "offline"
  | "conversations"
  | "openConversation"
  | "setAttachments"
  | "setSheet"
  | "setError"
  | "requestNavigation"
  | "loadOverview"
>;

/**
 * Terminal shells and Git state outlive the tools sheet, not the client.
 * Shells even wait for screens that go while the sign-in stays.
 */
export function useClientResources(
  client: OpenCuriaClient | null,
  registerResource: (dispose: () => void) => () => void,
): void {
  useEffect(() => {
    if (!client) return;
    const unregister = registerResource(() => {
      releaseTerminalSessions(client);
      releaseGitControllers(client);
    });
    return () => {
      unregister();
      leaveTerminalSessions(client);
      releaseGitControllers(client);
    };
  }, [client, registerResource]);
}

/** Notifications of the chat on screen are not shown, and leave once it opens. */
export function useViewedNotification(activeSessionId: string | null): void {
  useEffect(() => {
    setViewedNotificationSession(activeSessionId);
    const appState = AppState.addEventListener("change", (state) => {
      if (state === "active") setViewedNotificationSession(activeSessionId);
    });
    return () => {
      appState.remove();
      setViewedNotificationSession(null);
    };
  }, [activeSessionId]);
}

/** The home screen widget's More tile shows every app. */
export function useWidgetAppsRequest(
  setSheet: WorkspaceChat["setSheet"],
): void {
  const { appsRequested, consumeAppsRequest } = useAppsWidgetRequests();
  useEffect(() => {
    if (!appsRequested) return;
    consumeAppsRequest();
    void KeyboardController.dismiss().catch(() => undefined);
    setSheet("apps");
  }, [appsRequested, consumeAppsRequest, setSheet]);
}

/** The HTTP status of a failed request, if it carries one. */
function failureStatus(cause: unknown): unknown {
  return cause && typeof cause === "object" && "status" in cause
    ? cause.status
    : undefined;
}

/**
 * The workspace of a notification's conversation, resolved through
 * authenticated REST: a push cannot grant access to another account's
 * workspace or silently open a different session.
 */
async function notificationWorkspace(
  client: OpenCuriaClient,
  target: NotificationTarget,
): Promise<Workspace> {
  const [owner, sessions] = await Promise.all([
    client.workspaces.get(target.workspaceId),
    client.harness.listSessions(target.workspaceId),
  ]);
  if (!sessions.some((item) => item.id === target.sessionId))
    throw Object.assign(
      new Error("This conversation is no longer available."),
      { status: 404 },
    );
  return owner;
}

/** Shows the workspace's chat the notification points to. */
function openNotificationChat(
  chat: NotificationChatHost,
  owner: Workspace,
  target: NotificationTarget,
): void {
  chat.setWorkspaces((rows) =>
    rows.some((item) => item.id === owner.id) ? rows : [...rows, owner],
  );
  chat.setSheet(null);
  chat.setAttachments([]);
  chat.requestNavigation(owner.id, {
    sessionId: target.sessionId,
    notificationTarget: target,
  });
}

/**
 * Opens the conversation a notification points to once the screen is
 * signed in to its organization, online and loaded; `retries` counts the
 * user's retries. The navigation it starts does not cancel it.
 */
export function useNotificationNavigation(
  chat: NotificationChatHost,
  retries: number,
): void {
  const { state, controller } = useNotifications();
  const { target } = state;
  const { client, loading, offline } = chat;
  const organizationId = chat.session?.organizationId;
  const latest = useLatest(chat);
  useEffect(() => {
    if (!target || !client || loading || offline) return;
    if (target.organizationId !== organizationId) return;
    let active = true;
    const revision = latest().navigationRevision();
    const current = () => active && revision === latest().navigationRevision();
    void notificationWorkspace(client, target)
      .then((owner) => {
        if (current()) openNotificationChat(latest(), owner, target);
      })
      .catch((cause: unknown) => {
        if (!current()) return;
        const status = failureStatus(cause);
        if (status === 403 || status === 404) {
          latest().setError(
            "This notification's conversation is no longer available.",
          );
          controller?.consumeTarget(target);
        } else
          latest().setError(
            "Could not open this conversation. Check your connection and retry.",
          );
      });
    return () => {
      active = false;
    };
  }, [
    target,
    controller,
    client,
    loading,
    offline,
    retries,
    organizationId,
    latest,
  ]);
}

/** Opening chats from the sidebar and scheduled runs, and marking all read. */
export function useMainActions(
  chat: MainActionsHost,
  setDrawerError: (error: string | null) => void,
) {
  const { workspaces, offline } = chat;
  const openConversation = (row: HarnessConversation) => {
    const owner = workspaces.find((item) => item.id === row.workspace_id);
    // Offline, a saved chat opens even when its workspace was not saved.
    if (!owner && !offline) {
      setDrawerError("This conversation’s workspace is no longer available.");
      return;
    }
    setDrawerError(null);
    chat.openConversation(row);
  };
  /** A scheduled run's chat; its workspace may be removed or unshared since. */
  const openRunChat = (runWorkspaceId: string, sessionId: string) => {
    const owner = workspaces.find((item) => item.id === runWorkspaceId);
    if (!owner || !isListed(owner)) {
      showToast({
        title: "Chat unavailable",
        message: "The workspace of this run is no longer available.",
        tone: "error",
      });
      return;
    }
    chat.setAttachments([]);
    chat.setSheet(null);
    chat.setError(null);
    chat.requestNavigation(owner.id, { sessionId });
  };
  const markAllRead = async () => {
    const { client } = chat;
    if (!client) return;
    const running = new Set(
      workspaces
        .filter((item) => item.status === "running")
        .map((item) => item.id),
    );
    try {
      await Promise.all(
        chat.conversations
          .filter((row) => row.unread && running.has(row.workspace_id))
          .map((row) => client.harness.markRead(row.session_id)),
      );
      await chat.loadOverview(true);
    } catch (cause) {
      setDrawerError(
        errorMessage(cause, "Could not mark conversations as read."),
      );
    }
  };
  return { openConversation, openRunChat, markAllRead };
}

/** The agents, models and recent models scheduled tasks choose from. */
export function useAgentCatalog(
  chat: Pick<
    WorkspaceChat,
    | "engines"
    | "models"
    | "engineModels"
    | "agentConfigs"
    | "recentModels"
    | "catalogError"
  >,
): AgentCatalog {
  const { engines, models, engineModels, agentConfigs, recentModels } = chat;
  const error = chat.catalogError;
  return useMemo<AgentCatalog>(
    () => ({
      engines,
      models,
      engineModels,
      agentConfigs,
      recentModelIds: recentModels.map((entry) => entry.id),
      error,
    }),
    [engines, models, engineModels, agentConfigs, recentModels, error],
  );
}

/** Until its first message, a new chat can still change workspace. */
export function newChatWorkspace(
  chat: Pick<
    WorkspaceChat,
    "workspace" | "offline" | "navigation" | "workspaces" | "moveNewChat"
  > & { chat: Pick<WorkspaceChat["chat"], "activeSessionId"> },
) {
  const { workspace } = chat;
  if (!workspace || chat.offline) return undefined;
  if (chat.chat.activeSessionId || chat.navigation?.sessionId) return undefined;
  return {
    name: workspace.name,
    actions: workspacePickerActions(chat.workspaces, workspace.id),
    onSelect: chat.moveNewChat,
  };
}

/**
 * Git, Desktop, Terminal and Files need the workspace's VM and runner, and
 * its use: workspaces shared for previews only offer no tools.
 */
export function toolsAvailable(
  chat: Pick<WorkspaceChat, "workspace" | "offline" | "isTransitioning">,
): boolean {
  const { workspace } = chat;
  return (
    !chat.offline &&
    workspace?.status === "running" &&
    workspaceAllows(workspace, "use") &&
    workspace.runner_online &&
    !chat.isTransitioning
  );
}

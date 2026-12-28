import { useCallback, useEffect, useRef } from "react";

import type {
  HarnessConversation,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { OfflineAccount } from "../offline/offlineStore";
import {
  SavedChatView,
  SavedChatWriter,
  conversationFromSession,
} from "../offline/savedChats";
import type { ChatController } from "../state/chat/chatController";
import { errorMessage } from "@opencuria/client/failures";
import type { ChatNavigationRequest, ChatNavigator } from "./chatNavigator";

/** The callbacks a host passes to the workspace chat. */
export interface ChatHostCallbacks {
  /** A pending request (a notification) owns navigation; retries wait for it. */
  navigationBlocked?: boolean;
  /** Retrying a stuck navigation also retries this screen's own requests. */
  onRetryNavigation?: () => void;
  /** A navigation completed. */
  onNavigated?: (request: ChatNavigationRequest) => void;
  /** Also refreshed when OpenCuria returns to the foreground. */
  onForegroundRefresh?: () => Promise<unknown>;
}

/** The latest state the lifecycle callbacks read when they run. */
interface LatestChat {
  offline: boolean;
  options: ChatHostCallbacks;
  workspaces: Workspace[];
  conversations: HarnessConversation[];
}

/** What the lifecycle uses of the live chat controller. */
type LifecycleController = Pick<
  ChatController,
  "newChat" | "openWorkspace" | "refresh" | "subscribe" | "getSnapshot"
>;

export interface LifecycleInput {
  controller: LifecycleController | null;
  navigator: ChatNavigator;
  offline: boolean;
  saved: Pick<OfflineAccount, "saveChat"> | null;
  savedView: Pick<SavedChatView, "open">;
  loadOverview: (background?: boolean) => Promise<void>;
  loadCatalogs: () => Promise<void>;
  setError: (error: string | null) => void;
  latest: () => LatestChat;
}

/** Each client loads its lists and catalogs; going on- or offline reloads. */
function useChatLoads({
  navigator,
  offline,
  loadOverview,
  loadCatalogs,
}: LifecycleInput): void {
  useEffect(() => {
    void loadOverview();
    void loadCatalogs();
    return () => {
      navigator.retire();
    };
  }, [navigator, loadOverview, loadCatalogs]);

  // Going offline or back online moves the open chat to the other source
  // (the copy saved on this device or the server) and reloads the lists.
  const previousOffline = useRef(offline);
  useEffect(() => {
    if (previousOffline.current === offline) return;
    previousOffline.current = offline;
    void loadOverview(true);
    if (!offline) void loadCatalogs();
  }, [offline, loadOverview, loadCatalogs]);
}

/** Where a navigation opens its chat. */
interface ChatSources {
  offline: boolean;
  controller: LifecycleController | null;
  savedView: Pick<SavedChatView, "open">;
}

/** Opens what a navigation asks for, offline from the copy saved here. */
function openTarget(
  request: ChatNavigationRequest,
  { offline, controller, savedView }: ChatSources,
): Promise<void> | null {
  const sessionId = request.newChat ? undefined : request.sessionId;
  if (offline) return savedView.open(request.workspaceId, sessionId);
  if (!controller) return null;
  return request.newChat
    ? controller.newChat(request.workspaceId)
    : controller.openWorkspace(request.workspaceId, request.sessionId);
}

/** Runs the latest navigation; an older one's result no longer counts. */
function useNavigationRunner(
  navigation: ChatNavigationRequest | null,
  {
    controller,
    offline,
    savedView,
    navigator,
    setError,
    latest,
  }: LifecycleInput,
): void {
  useEffect(() => {
    if (!navigation) return;
    // It runs again when the chat on screen changes its source.
    const run = openTarget(navigator.destination(navigation), {
      offline,
      controller,
      savedView,
    });
    if (!run) return;
    let alive = true;
    run
      .then(() => {
        if (!alive || !navigator.complete(navigation)) return;
        setError(null);
        latest().options.onNavigated?.(navigation);
      })
      .catch((cause: unknown) => {
        if (alive && navigator.isLatest(navigation.revision))
          setError(errorMessage(cause, "Could not load conversations."));
      });
    return () => {
      alive = false;
    };
  }, [controller, navigation, offline, savedView, navigator, setError, latest]);
}

/** The chat being read is saved, so it opens offline later. */
function useSavedChatWriter({
  controller,
  saved,
  offline,
  latest,
}: LifecycleInput): void {
  useEffect(() => {
    if (!controller || !saved || offline) return;
    const row = (session: HarnessSession) => {
      const { conversations, workspaces } = latest();
      const name =
        workspaces.find((item) => item.id === session.workspace_id)?.name ?? "";
      return (
        conversations.find((item) => item.session_id === session.id) ??
        conversationFromSession(session, name)
      );
    };
    return new SavedChatWriter(controller, saved, row).start();
  }, [controller, saved, offline, latest]);
}

/**
 * The chat's lifecycle: loads per client, reloads when connectivity changes,
 * runs navigations and saves the chat being read.
 */
export function useChatLifecycle(
  navigation: ChatNavigationRequest | null,
  input: LifecycleInput,
): void {
  useChatLoads(input);
  useNavigationRunner(navigation, input);
  useSavedChatWriter(input);
}

/** What refreshing needs besides the lifecycle parts. */
export interface RefreshInput extends LifecycleInput {
  hasClient: boolean;
  /** Reconnects the session (offline). */
  retry: () => Promise<void>;
  registerForegroundRefresh: (refresh: () => Promise<void>) => () => void;
}

/**
 * Pull-to-refresh and the foreground refresh: lists, chat and catalogs
 * reload, then a navigation that never completed starts again.
 */
export function useChatRefresh(input: RefreshInput): () => Promise<void> {
  const { hasClient, controller, navigator, latest } = input;
  const { loadOverview, loadCatalogs, retry } = input;
  const retryPendingNavigation = useCallback(() => {
    const { options } = latest();
    if (!options.navigationBlocked) navigator.retry();
    options.onRetryNavigation?.();
  }, [navigator, latest]);

  const { registerForegroundRefresh } = input;
  useEffect(
    () =>
      registerForegroundRefresh(async () => {
        // Offline, the session reconnects first; going online reloads.
        if (!hasClient || !controller || latest().offline) return;
        await Promise.allSettled([
          loadOverview(true),
          controller.refresh(),
          loadCatalogs(),
          latest().options.onForegroundRefresh?.(),
        ]);
        retryPendingNavigation();
      }),
    [
      hasClient,
      controller,
      loadOverview,
      loadCatalogs,
      latest,
      registerForegroundRefresh,
      retryPendingNavigation,
    ],
  );

  return useCallback(async () => {
    if (!hasClient) return;
    if (latest().offline) {
      await retry();
      return;
    }
    await Promise.allSettled([loadOverview(true), controller?.refresh()]);
    retryPendingNavigation();
  }, [
    hasClient,
    controller,
    loadOverview,
    latest,
    retry,
    retryPendingNavigation,
  ]);
}

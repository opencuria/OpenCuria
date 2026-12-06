import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { AppState } from "react-native";
import { KeyboardController } from "react-native-keyboard-controller";

import type { HarnessConversation } from "@opencuria/chat-core/harness";
import { isNewChatModelMissing } from "@opencuria/chat-core/harnessModels";
import type { ScheduledTask } from "@opencuria/chat-core/scheduledTasks";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { ComposerAttachment } from "../platform/pickers";
import { subagentHeader } from "../components/subagentHeader";
import { appScope } from "../state/session/accountScope";
import type { NotificationTarget } from "../notifications/target";
import { offlineStore } from "../offline/offlineStore";
import {
  SavedChatView,
  SavedChatWriter,
  conversationFromSession,
} from "../offline/savedChats";
import { useSession } from "../state/session/SessionContext";
import { errorMessage } from "../state/errors";
import { useVoiceDictation } from "../voice/useVoiceDictation";
import { ChatController } from "../state/chat/chatController";
import type { ChatControllerSnapshot } from "../state/chat/chatSnapshot";
import { useChatDraft } from "../state/useChatDraft";
import { useChatCatalogs } from "./useChatCatalogs";
import { useChatComposer } from "./useChatComposer";
import { useChatMedia } from "./useChatMedia";
import { useConversationActions } from "./useConversationActions";
import { useModelSelection } from "./useModelSelection";
import {
  HIDDEN_WORKSPACE_STATES,
  isChatReady,
  useWorkspaceOverview,
  type ChatNavigationRequest,
} from "./useWorkspaceOverview";

export const EMPTY_CHAT: ChatControllerSnapshot = {
  sessions: [],
  messages: [],
  todos: [],
  permissions: [],
  questions: [],
  steers: [],
  scheduled: [],
  activeSessionId: null,
  activeSession: null,
  activeSessionLineage: [],
  workspaceId: null,
  loading: false,
  error: null,
  connected: false,
  busy: false,
};
const noopSubscribe = (_listener: () => void) => () => undefined;
const emptySnapshot = () => EMPTY_CHAT;

export interface WorkspaceChatOptions {
  /**
   * Keep the chat in this workspace: the app companion shows only the
   * workspace its app comes from. Without it, the chat may move between
   * workspaces and opens a usable one first.
   */
  workspaceId?: string;
  /**
   * With `workspaceId`: the chat that opens first, e.g. the last one used;
   * without one (or when it is gone) the workspace's newest chat.
   */
  initialSessionId?: string | null;
  /** Sheets that stay open offline; every other sheet closes. */
  offlineSheets?: ReadonlySet<string>;
  /** Shown over an open app (the companion): recordings keep its sounds. */
  overApp?: boolean;
  /** A pending request (a notification) owns navigation; retries wait for it. */
  navigationBlocked?: boolean;
  /** Retrying a stuck navigation also retries this screen's own requests. */
  onRetryNavigation?: () => void;
  /** A navigation starts without a notification target. */
  onNavigationRequest?: (request: ChatNavigationRequest) => void;
  /** A navigation completed. */
  onNavigated?: (request: ChatNavigationRequest) => void;
  /** Also refreshed when OpenCuria returns to the foreground. */
  onForegroundRefresh?: () => Promise<unknown>;
  /** "Send later" created a task (a new chat that starts later). */
  onScheduledTask?: (task: ScheduledTask) => void;
  /** Open Settings on a page, e.g. `["providers"]`. */
  onOpenSettings?: (path: string[]) => void;
}

/**
 * Everything one workspace chat needs, shared by OpenCuria's main screen and
 * the companion over an open app: lists, catalogs, the chat controller, the
 * draft, dictation, sending, editing, scheduling, gates and navigation.
 * Screens add their chrome (drawer or sheet) around `WorkspaceChatView`.
 */
export function useWorkspaceChat(options: WorkspaceChatOptions = {}) {
  const {
    client,
    session,
    user,
    offline,
    retry,
    registerResource,
    registerForegroundRefresh,
  } = useSession();
  const optionsRef = useRef(options);
  optionsRef.current = options;
  const lockedWorkspaceId = options.workspaceId ?? null;
  const offlineRef = useRef(offline);
  offlineRef.current = offline;
  const controller = useMemo(
    () =>
      client
        ? new ChatController(client, {
            isVisible: () => AppState.currentState === "active",
          })
        : null,
    [client],
  );
  const subscribe = controller?.subscribe ?? noopSubscribe;
  const getSnapshot = controller?.getSnapshot ?? emptySnapshot;
  const liveChat = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  // The account's chats, lists and pictures saved for offline use.
  const accountScope = appScope(
    client?.api.baseUrl ?? "",
    session?.organizationId,
    user?.id,
  );
  const hasUser = Boolean(user);
  const saved = useMemo(
    () => (hasUser ? offlineStore().account(accountScope) : null),
    [hasUser, accountScope],
  );
  const savedRef = useRef(saved);
  savedRef.current = saved;
  const savedView = useMemo(() => new SavedChatView(saved), [saved]);
  const savedChat = useSyncExternalStore(
    savedView.subscribe,
    savedView.getSnapshot,
    savedView.getSnapshot,
  );
  // Offline, the chat on screen is the copy saved on this device.
  const chat = offline ? savedChat : liveChat;

  const mountedRef = useRef(false);
  const clientRef = useRef(client);
  const [workspaceId, setWorkspaceId] = useState<string | null>(null);
  const [navigation, setNavigation] = useState<ChatNavigationRequest | null>(
    null,
  );
  const [completedNavigationRevision, setCompletedNavigationRevision] =
    useState(0);
  const navigationRevision = useRef(0);
  const selectedWorkspaceRef = useRef<string | null>(null);
  selectedWorkspaceRef.current = workspaceId;
  const generation = useRef(0);
  const [error, setError] = useState<string | null>(null);
  const [sheet, setSheet] = useState<string | null>(null);
  const [attachments, setAttachments] = useState<ComposerAttachment[]>([]);
  const [file, setFile] = useState<string | null>(null);
  const [offlineNoticeHidden, setOfflineNoticeHidden] = useState(false);
  const [noticeInset, setNoticeInset] = useState(0);

  const catalogs = useChatCatalogs({
    client,
    mountedRef,
    clientRef,
    offlineRef,
  });
  const { loadCatalogs } = catalogs;
  const overview = useWorkspaceOverview({
    client,
    lockedWorkspaceId,
    initialSessionId: options.initialSessionId,
    mountedRef,
    clientRef,
    offlineRef,
    savedRef,
    selectedWorkspaceRef,
    navigationRevision,
    setWorkspaceId,
    setNavigation,
    setError,
    loadCatalogs,
  });
  const {
    loadOverviewRef,
    workspaces,
    conversations,
    loading,
    workspacesError,
    loadOverview,
  } = overview;
  const loadCatalogsRef = useRef(loadCatalogs);
  loadCatalogsRef.current = loadCatalogs;
  const selection = useModelSelection({
    client,
    workspaceId,
    activeSessionId: chat.activeSessionId,
    activeSession: chat.activeSession,
    engines: catalogs.engines,
    models: catalogs.models,
    engineModels: catalogs.engineModels,
    agentConfigs: catalogs.agentConfigs,
    onNewChatEngine: (next) =>
      followDraft(
        (from, to) => !from.sessionId && !to.sessionId && to.harnessId === next,
      ),
  });
  const {
    keepSelection,
    setMode,
    harness,
    model,
    effort,
    setSkillIds,
    ...selected
  } = selection;
  // Each chat, new chat and engine keeps its own draft, as in the webapp.
  const draftScope = useMemo(
    () =>
      chat.workspaceId
        ? {
            workspaceId: chat.workspaceId,
            sessionId: chat.activeSessionId,
            harnessId: chat.activeSessionId
              ? (chat.activeSession?.harness_id ?? "native")
              : harness,
          }
        : null,
    [
      chat.workspaceId,
      chat.activeSessionId,
      chat.activeSession?.harness_id,
      harness,
    ],
  );
  const {
    draft,
    setDraft,
    followNext: followDraft,
    editDraft,
    flush: flushDrafts,
  } = useChatDraft(saved, draftScope);
  // Dictation's text goes to the draft of the chat it was recorded in.
  const voice = useVoiceDictation({
    client,
    account: hasUser ? accountScope : null,
    offline,
    scope: draftScope,
    editDraft,
    flushDrafts,
    onOpenSettings: () => optionsRef.current.onOpenSettings?.(["providers"]),
    mixWithOthers: options.overApp,
  });

  const workspace = workspaces.find((item) => item.id === workspaceId) ?? null;
  const isTransitioning = Boolean(
    workspace?.active_operation || workspace?.intervention_required,
  );
  const ready = !offline && Boolean(workspace && isChatReady(workspace));
  const contextKey = `${client?.api.baseUrl ?? ""}:${session?.organizationId ?? ""}:${workspaceId ?? ""}:${chat.activeSessionId ?? "new"}`;
  useEffect(() => {
    setFile(null);
    setSheet((current) => (current === "file" ? null : current));
  }, [contextKey]);
  const activeIsSubtask = Boolean(chat.activeSession?.parent_id);
  const navigationReady = Boolean(
    workspaceId &&
    navigation?.workspaceId === workspaceId &&
    navigation.revision === navigationRevision.current &&
    navigation.revision === completedNavigationRevision &&
    chat.workspaceId === workspaceId &&
    !chat.loading,
  );
  /** The chat cannot take a message, as opposed to one being on its way. */
  const chatUnavailable = !navigationReady || !ready || activeIsSubtask;
  /** A new chat cannot start without a model; the server would refuse it. */
  const missingModel =
    !offline && !chat.activeSessionId && isNewChatModelMissing(harness, model);
  /** No usable workspace yet: the empty chat shows the first-run guide. */
  const needsSetup =
    !lockedWorkspaceId &&
    !offline &&
    !loading &&
    !workspacesError &&
    workspaces.every((item) => HIDDEN_WORKSPACE_STATES.has(item.status));
  /** The agent is working: a message goes into its running turn. */
  const steering =
    navigationReady &&
    !activeIsSubtask &&
    chat.activeSession?.status === "busy";
  const { media, resolveMedia } = useChatMedia({
    client,
    workspaceId,
    organizationId: session?.organizationId,
    saved,
    offline,
    activeSessionId: chat.activeSessionId,
    registerResource,
  });
  const composer = useChatComposer({
    client,
    controller,
    chat,
    offline,
    workspace,
    navigationReady,
    ready,
    activeIsSubtask,
    chatUnavailable,
    harness,
    mode: selection.mode,
    model,
    effort,
    setMode,
    setSkillIds,
    draft,
    setDraft,
    followDraft,
    setAttachments,
    generation,
    selectedWorkspaceRef,
    loadOverview,
    setError,
    onScheduledTask: (task: ScheduledTask) =>
      optionsRef.current.onScheduledTask?.(task),
  });
  const { setEditing, setComposerText } = composer;
  const actions = useConversationActions({
    client,
    controller,
    workspaceId,
    loadOverview,
    setError,
    setSheet,
  });

  useEffect(() => {
    if (!controller) return;
    const dispose = () => {
      controller.dispose();
    };
    const unregister = registerResource(dispose);
    return () => {
      unregister();
      dispose();
    };
  }, [controller, registerResource]);

  useEffect(() => {
    mountedRef.current = true;
    clientRef.current = client;
    generation.current += 1;
    selectedWorkspaceRef.current = null;
    setWorkspaceId(null);
    setNavigation(null);
    setAttachments([]);
    if (client) {
      void loadOverview();
      void loadCatalogs();
    }
    return () => {
      mountedRef.current = false;
      if (clientRef.current === client) clientRef.current = null;
      generation.current += 1;
    };
  }, [client, loadOverview, loadCatalogs]);

  const retryPendingNavigation = useCallback(() => {
    if (
      navigation &&
      navigation.revision === navigationRevision.current &&
      navigation.revision !== completedNavigationRevision &&
      !optionsRef.current.navigationBlocked
    ) {
      const revision = ++navigationRevision.current;
      setNavigation({ ...navigation, revision });
    }
    optionsRef.current.onRetryNavigation?.();
  }, [navigation, completedNavigationRevision]);

  useEffect(
    () =>
      registerForegroundRefresh(async () => {
        // Offline, the session reconnects first; going online reloads.
        if (!client || !controller || offlineRef.current) return;
        await Promise.allSettled([
          loadOverview(true),
          controller.refresh(),
          loadCatalogs(),
          optionsRef.current.onForegroundRefresh?.(),
        ]);
        retryPendingNavigation();
      }),
    [
      client,
      controller,
      loadOverview,
      loadCatalogs,
      registerForegroundRefresh,
      retryPendingNavigation,
    ],
  );

  useEffect(() => {
    if (!navigation || (!offline && !controller)) return;
    let alive = true;
    const request = navigation;
    const run = offline
      ? savedView.open(
          request.workspaceId,
          request.newChat ? undefined : request.sessionId,
        )
      : request.newChat
        ? controller!.newChat(request.workspaceId)
        : controller!.openWorkspace(request.workspaceId, request.sessionId);
    void run
      .then(() => {
        if (alive && request.revision === navigationRevision.current) {
          setCompletedNavigationRevision(request.revision);
          setError(null);
          optionsRef.current.onNavigated?.(request);
        }
      })
      .catch((cause: unknown) => {
        if (alive && request.revision === navigationRevision.current)
          setError(errorMessage(cause, "Could not load conversations."));
      });
    return () => {
      alive = false;
    };
  }, [controller, navigation, offline, savedView]);

  // Going offline or back online moves the open chat to the other source
  // (the copy saved on this device or the server) and reloads the lists.
  const previousOffline = useRef(offline);
  useEffect(() => {
    if (previousOffline.current === offline) return;
    previousOffline.current = offline;
    setOfflineNoticeHidden(false);
    setError(null);
    if (offline) {
      setFile(null);
      const keep = optionsRef.current.offlineSheets;
      setSheet((current) => (current && !keep?.has(current) ? null : current));
    }
    void loadOverviewRef.current(true);
    if (!offline) void loadCatalogsRef.current();
  }, [offline]);

  // The chat being read is saved, so it opens offline later.
  const conversationsRef = useRef(conversations);
  conversationsRef.current = conversations;
  const workspacesRef = useRef(workspaces);
  workspacesRef.current = workspaces;
  useEffect(() => {
    if (!controller || !saved || offline) return;
    const writer = new SavedChatWriter(
      controller,
      saved,
      (session) =>
        conversationsRef.current.find((row) => row.session_id === session.id) ??
        conversationFromSession(
          session,
          workspacesRef.current.find((item) => item.id === session.workspace_id)
            ?.name ?? "",
        ),
    );
    return writer.start();
  }, [controller, saved, offline]);

  const refresh = useCallback(async () => {
    if (!client) return;
    if (offlineRef.current) {
      await retry();
      return;
    }
    await Promise.allSettled([loadOverview(true), controller?.refresh()]);
    retryPendingNavigation();
  }, [client, controller, loadOverview, retry, retryPendingNavigation]);

  const requestNavigation = (
    workspaceId: string,
    options: {
      sessionId?: string;
      newChat?: boolean;
      notificationTarget?: NotificationTarget;
    } = {},
  ) => {
    // The chat opened next shows its own draft.
    followDraft(null);
    setEditing(null);
    const revision = ++navigationRevision.current;
    generation.current += 1;
    selectedWorkspaceRef.current = workspaceId;
    setWorkspaceId(workspaceId);
    const request = { revision, workspaceId, ...options };
    optionsRef.current.onNavigationRequest?.(request);
    setNavigation(request);
  };

  /** Opens a chat of the lists; screens check that its workspace exists. */
  const openConversation = (row: HarnessConversation) => {
    setAttachments([]);
    setSheet(null);
    requestNavigation(row.workspace_id, { sessionId: row.session_id });
  };

  const openWorkspace = (chosen: Workspace) => {
    setError(null);
    requestNavigation(chosen.id, { newChat: isChatReady(chosen) });
  };

  const chooseWorkspace = (chosen: Workspace) => {
    setAttachments([]);
    setSkillIds([]);
    setSheet(null);
    openWorkspace(chosen);
  };

  /** A new chat keeps its draft, attachments, skills and model in another workspace. */
  const moveNewChat = (id: string) => {
    const chosen = workspaces.find((item) => item.id === id);
    if (!chosen || chosen.id === workspaceId) return;
    keepSelection.current = true;
    openWorkspace(chosen);
    followDraft(
      (from, to) =>
        !from.sessionId && !to.sessionId && to.workspaceId === chosen.id,
    );
  };

  const newChat = () => {
    if (!workspace || !ready) return;
    setAttachments([]);
    setSkillIds([]);
    setError(null);
    setSheet(null);
    requestNavigation(workspace.id, { newChat: true });
  };

  const activeConversation =
    conversations.find((row) => row.session_id === chat.activeSessionId) ??
    null;
  /** A subagent's conversation opens like a page pushed onto its parent chat. */
  const subagent = subagentHeader(
    chat.activeSession,
    chat.activeSessionLineage,
  );
  const openRelatedChat = (sessionId: string) => {
    if (workspaceId) requestNavigation(workspaceId, { sessionId });
  };
  /** Sheets cover the chat, so the keyboard closes before one opens. */
  const openSheet = (name: string) => {
    void KeyboardController.dismiss().catch(() => undefined);
    setSheet(name);
  };
  const closeSheet = (name: string) => {
    setSheet((current) => (current === name ? null : current));
  };
  const insertIntoChat = chatUnavailable
    ? undefined
    : (text: string) => {
        setComposerText((current) =>
          !current || /\s$/.test(current)
            ? `${current}${text}`
            : `${current} ${text}`,
        );
        setSheet(null);
        setFile(null);
      };
  const openFile = (target: string) => {
    setFile(target);
    openSheet("file");
  };
  const closeFile = () => {
    setSheet(null);
    setFile(null);
  };

  return {
    client,
    session,
    user,
    offline,
    controller,
    chat,
    accountScope,
    saved,
    workspaces: overview.workspaces,
    setWorkspaces: overview.setWorkspaces,
    conversations,
    skills: overview.skills,
    loading,
    workspacesError,
    loadOverview,
    refreshWorkspaces: overview.refreshWorkspaces,
    workspace,
    workspaceId,
    ...catalogs,
    error,
    setError,
    navigation,
    /** Counts navigations; a stale async result compares against it. */
    navigationRevision,
    navigationReady,
    ready,
    isTransitioning,
    chatUnavailable,
    missingModel,
    needsSetup,
    steering,
    contextKey,
    media,
    resolveMedia,
    sheet,
    setSheet,
    openSheet,
    closeSheet,
    file,
    openFile,
    closeFile,
    offlineNoticeHidden,
    setOfflineNoticeHidden,
    noticeInset,
    setNoticeInset,
    attachments,
    setAttachments,
    ...composer,
    draft,
    /** The chat whose draft is on screen; dictation and recordings go there. */
    draftScope,
    ...selected,
    harness,
    model,
    effort,
    setSkillIds,
    voice,
    ...actions,
    refresh,
    requestNavigation,
    openConversation,
    openWorkspace,
    chooseWorkspace,
    moveNewChat,
    newChat,
    openRelatedChat,
    subagent,
    activeConversation,
    activeIsSubtask,
    insertIntoChat,
  };
}

export type WorkspaceChat = ReturnType<typeof useWorkspaceChat>;

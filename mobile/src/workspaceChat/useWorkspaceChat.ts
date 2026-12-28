import { useMemo, useState, useSyncExternalStore } from "react";

import type { ScheduledTask } from "@opencuria/chat-core/scheduledTasks";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { subagentHeader } from "../components/subagentHeader";
import { runSent } from "../notifications/NotificationContext";
import type { ComposerAttachment } from "../platform/pickers";
import { useSession } from "../state/session/SessionContext";
import { useChatDraft } from "../state/useChatDraft";
import { useLatest } from "../ui/useLatest";
import { useVoiceDictation } from "../voice/useVoiceDictation";
import { chatFlags } from "./chatFlags";
import { chatNavigationActions } from "./chatNavigationActions";
import { ChatNavigator, type ChatNavigationRequest } from "./chatNavigator";
import { rememberRun } from "./composerSubmit";
import { useChatCatalogs } from "./useChatCatalogs";
import { useChatComposer } from "./useChatComposer";
import {
  useChatLifecycle,
  useChatRefresh,
  type ChatHostCallbacks,
} from "./useChatLifecycle";
import { useChatMedia } from "./useChatMedia";
import { useChatSheets } from "./useChatSheets";
import { useChatSource } from "./useChatSource";
import { useConversationActions } from "./useConversationActions";
import { useModelSelection } from "./useModelSelection";
import { useWorkspaceOverview } from "./useWorkspaceOverview";
import { WorkspaceOverviewStore } from "./workspaceOverview";

export interface WorkspaceChatOptions extends ChatHostCallbacks {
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
  /** A navigation starts without a notification target. */
  onNavigationRequest?: (request: ChatNavigationRequest) => void;
  /** "Send later" created a task (a new chat that starts later). */
  onScheduledTask?: (task: ScheduledTask) => void;
  /** Open Settings on a page, e.g. `["providers"]`. */
  onOpenSettings?: (path: string[]) => void;
}

/** The navigation and lists of one account; both start over with a client. */
function useAccountStores(
  client: OpenCuriaClient | null,
  setError: (error: string | null) => void,
) {
  return useMemo(() => {
    const navigator = new ChatNavigator();
    const overview = new WorkspaceOverviewStore({
      client,
      navigator,
      report: setError,
    });
    return { navigator, overview };
  }, [client, setError]);
}

/** Composer attachments; another account starts without any. */
function useAttachments(client: OpenCuriaClient | null) {
  const [attachments, setAttachments] = useState<ComposerAttachment[]>([]);
  const [owner, setOwner] = useState(client);
  if (owner !== client) {
    setOwner(client);
    setAttachments([]);
  }
  return [attachments, setAttachments] as const;
}

/**
 * The account, its lists and catalogs, the navigation and the chat source:
 * what every other part of the workspace chat builds on.
 */
function useChatBase(options: WorkspaceChatOptions) {
  const session = useSession();
  const { client, offline } = session;
  const lockedWorkspaceId = options.workspaceId ?? null;
  const source = useChatSource({
    client,
    organizationId: session.session?.organizationId,
    userId: session.user?.id,
    offline,
    registerResource: session.registerResource,
    onRunSent: (run, request) => {
      const name = overview.workspaces.find(
        (item) => item.id === run.workspaceId,
      )?.name;
      runSent({ ...run, workspaceName: name ?? "" }, request);
    },
    onMoved: (from, to) => {
      stores.navigator.follow(from, to);
    },
    onResumed: (accepted, model) => {
      const { rememberModel } = catalogs;
      rememberRun({ model, rememberModel }, accepted);
    },
  });
  const [error, setError] = useState<string | null>(null);
  const [attachments, setAttachments] = useAttachments(client);
  const catalogs = useChatCatalogs(client, offline);
  const stores = useAccountStores(client, setError);
  const navigation = useSyncExternalStore(
    stores.navigator.subscribe,
    stores.navigator.getSnapshot,
    stores.navigator.getSnapshot,
  );
  const context = useLatest({
    offline,
    saved: source.saved,
    lockedWorkspaceId,
    initialSessionId: options.initialSessionId,
  });
  const overview = useWorkspaceOverview({
    realtime: client?.realtime ?? null,
    store: stores.overview,
    navigator: stores.navigator,
    lockedWorkspaceId,
    context,
    setError,
    loadCatalogs: catalogs.loadCatalogs,
  });
  return {
    ...{ session, client, offline, lockedWorkspaceId, source, navigation },
    ...{ error, setError, attachments, setAttachments, catalogs, overview },
    navigator: stores.navigator,
  };
}

type ChatBase = ReturnType<typeof useChatBase>;

/** The draft on screen, the model choice and dictation into the draft. */
function useChatInput(base: ChatBase, options: WorkspaceChatOptions) {
  const { client, catalogs, source, navigation } = base;
  const { chat } = source;
  const latest = useLatest(options);
  const selection = useModelSelection({
    client,
    workspaceId: navigation.workspaceId,
    activeSessionId: chat.activeSessionId,
    activeSession: chat.activeSession,
    ...catalogs,
  });
  // Each chat keeps its own draft and each workspace one for its new chat,
  // whichever engine that starts with: a loaded or picked engine must neither
  // hide the text nor end a recording.
  const sessionHarness = chat.activeSession?.harness_id ?? "native";
  const draftScope = useMemo(
    () =>
      chat.workspaceId
        ? {
            workspaceId: chat.workspaceId,
            sessionId: chat.activeSessionId,
            harnessId: sessionHarness,
          }
        : null,
    [chat.workspaceId, chat.activeSessionId, sessionHarness],
  );
  const drafts = useChatDraft(source.drafts, draftScope, (skillIds) => {
    selection.setSkillIds((current) => [...new Set([...current, ...skillIds])]);
  });
  // Dictation's text goes to the draft of the chat it was recorded in.
  const voice = useVoiceDictation({
    client,
    account: source.hasUser ? source.accountScope : null,
    offline: base.offline,
    scope: draftScope,
    editDraft: drafts.editDraft,
    flushDrafts: drafts.flush,
    onOpenSettings: () => latest().onOpenSettings?.(["providers"]),
    mixWithOthers: options.overApp,
  });
  return { selection, draftScope, drafts, voice };
}

type ChatInput = ReturnType<typeof useChatInput>;

/** The state part of the workspace chat that screens read. */
function workspaceChatState(
  base: ChatBase,
  { selection, drafts, draftScope, voice }: ChatInput,
  flags: ReturnType<typeof chatFlags>,
) {
  const { source, overview, navigation, navigator } = base;
  const { chat } = source;
  return {
    ...{ client: base.client, session: base.session.session },
    ...{ user: base.session.user, offline: base.offline },
    ...{ controller: source.controller, chat, saved: source.saved },
    transcript: source.transcript,
    accountScope: source.accountScope,
    ...overview,
    ...base.catalogs,
    ...{ error: base.error, setError: base.setError, ...flags },
    navigation: navigation.navigation,
    /** The latest navigation's revision; a stale async result compares against it. */
    navigationRevision: () => navigator.latestRevision,
    ...{ attachments: base.attachments, setAttachments: base.setAttachments },
    draft: drafts.draft,
    /** The chat whose draft is on screen; dictation and recordings go there. */
    draftScope,
    ...selection,
    voice,
    subagent: subagentHeader(chat.activeSession, chat.activeSessionLineage),
    activeConversation:
      overview.conversations.find(
        (row) => row.session_id === chat.activeSessionId,
      ) ?? null,
  };
}

/** Sending, editing and scheduling from the composer of the chat on screen. */
function useComposerPart(
  base: ChatBase,
  { selection, drafts }: ChatInput,
  flags: ReturnType<typeof chatFlags> & {
    workspace: ChatBase["overview"]["workspaces"][number] | null;
  },
  onScheduledTask: (task: ScheduledTask) => void,
) {
  const { source, overview } = base;
  return useChatComposer({
    ...flags,
    ...{ client: base.client, controller: source.controller },
    ...{ chat: source.chat, transcript: source.transcript },
    ...{ offline: base.offline, navigator: base.navigator },
    ...{ harness: selection.harness, mode: selection.mode },
    ...{ model: selection.model, effort: selection.effort },
    ...{ setMode: selection.setMode, setSkillIds: selection.setSkillIds },
    rememberModel: base.catalogs.rememberModel,
    ...{ outbox: source.drafts.outbox, setDraft: drafts.setDraft },
    ...{ followDraft: drafts.followNext, setAttachments: base.setAttachments },
    ...{ loadOverview: overview.loadOverview, setError: base.setError },
    onScheduledTask,
  });
}

/** Adds text (e.g. a file path) to what is typed and shows the chat again. */
function insertIntoComposer(
  composer: Pick<ReturnType<typeof useChatComposer>, "setComposerText">,
  sheets: Pick<ReturnType<typeof useChatSheets>, "setSheet" | "setFile">,
  text: string,
): void {
  composer.setComposerText((current) =>
    !current || /\s$/.test(current)
      ? `${current}${text}`
      : `${current} ${text}`,
  );
  sheets.setSheet(null);
  sheets.setFile(null);
}

/**
 * Everything one workspace chat needs, shared by OpenCuria's main screen and
 * the companion over an open app: lists, catalogs, the chat controller, the
 * draft, dictation, sending, editing, scheduling, gates and navigation.
 * Screens add their chrome (drawer or sheet) around `WorkspaceChatView`.
 */
export function useWorkspaceChat(options: WorkspaceChatOptions = {}) {
  const latest = useLatest(options);
  const base = useChatBase(options);
  const { client, offline, source, navigation, overview, navigator } = base;
  const { chat, controller } = source;
  const { workspaceId } = navigation;
  const input = useChatInput(base, options);
  const { selection, drafts } = input;
  const workspace =
    overview.workspaces.find((item) => item.id === workspaceId) ?? null;
  const flags = chatFlags({
    ...overview,
    ...{ chat, navigation, offline, workspace },
    lockedWorkspaceId: base.lockedWorkspaceId,
    ...{ harness: selection.harness, model: selection.model },
  });
  const organizationId = base.session.session?.organizationId;
  const contextKey = `${client?.api.baseUrl ?? ""}:${organizationId ?? ""}:${workspaceId ?? ""}:${chat.activeSessionId ?? "new"}`;
  const sheets = useChatSheets({
    ...{ contextKey, offline, offlineSheets: options.offlineSheets },
    setError: base.setError,
  });
  const media = useChatMedia({
    ...{ client, workspaceId, organizationId, saved: source.saved, offline },
    activeSessionId: chat.activeSessionId,
    registerResource: base.session.registerResource,
  });
  const composer = useComposerPart(
    base,
    input,
    { ...flags, workspace },
    (task) => latest().onScheduledTask?.(task),
  );
  const actions = useConversationActions({
    ...{ client, controller, workspaceId, setSheet: sheets.setSheet },
    ...{ loadOverview: overview.loadOverview, setError: base.setError },
  });
  const lifecycle = {
    ...{ controller, navigator, offline, saved: source.saved },
    ...{ savedView: source.savedView, loadOverview: overview.loadOverview },
    ...{ loadCatalogs: base.catalogs.loadCatalogs, setError: base.setError },
    latest: useLatest({
      ...{ offline, options, workspaces: overview.workspaces },
      conversations: overview.conversations,
    }),
  };
  useChatLifecycle(navigation.navigation, lifecycle);
  const refresh = useChatRefresh({
    ...lifecycle,
    hasClient: client !== null,
    retry: base.session.retry,
    registerForegroundRefresh: base.session.registerForegroundRefresh,
  });
  const navigationActions = chatNavigationActions({
    ...{ navigator, workspaceId, workspaces: overview.workspaces, workspace },
    ...{ ready: flags.ready, followDraft: drafts.followNext },
    endEdit: () => {
      composer.setEditing(null);
    },
    ...{ setAttachments: base.setAttachments, setSheet: sheets.setSheet },
    ...{ setSkillIds: selection.setSkillIds, setError: base.setError },
    carrySelection: selection.carrySelection,
    onNavigationRequest: (request) => latest().onNavigationRequest?.(request),
  });
  return {
    ...workspaceChatState(base, input, flags),
    ...{ workspace, workspaceId, contextKey, ...media, ...sheets },
    ...{ ...composer, ...actions, ...navigationActions, refresh },
    insertIntoChat: flags.chatUnavailable
      ? undefined
      : (text: string) => {
          insertIntoComposer(composer, sheets, text);
        },
  };
}

export type WorkspaceChat = ReturnType<typeof useWorkspaceChat>;

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type RefObject,
} from "react";

import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import { isWorkspaceReadyForChat } from "@opencuria/chat-core/workspaceReadiness";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { NotificationTarget } from "../notifications/target";
import type { OfflineAccount } from "../offline/offlineStore";
import { savedConversations } from "../offline/savedChats";
import { errorMessage } from "../state/errors";

export const HIDDEN_WORKSPACE_STATES = new Set([
  "removed",
  "deleted",
  "deleting",
  "pending_deletion",
]);

export interface ChatNavigationRequest {
  revision: number;
  workspaceId: string;
  sessionId?: string;
  newChat?: boolean;
  notificationTarget?: NotificationTarget;
}

/** A workspace whose chats can take a new message. */
export function isChatReady(workspace: Workspace): boolean {
  return isWorkspaceReadyForChat(
    workspace,
    Boolean(workspace.active_operation || workspace.intervention_required),
  );
}

/**
 * Workspaces, conversations and skills of the account, live from the server
 * or, offline, as saved on this device. Loading picks the workspace to show
 * when none (or a gone one) is selected and starts its navigation.
 */
export function useWorkspaceOverview({
  client,
  lockedWorkspaceId,
  initialSessionId,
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
}: {
  client: OpenCuriaClient | null;
  lockedWorkspaceId: string | null;
  initialSessionId: string | null | undefined;
  mountedRef: RefObject<boolean>;
  clientRef: RefObject<OpenCuriaClient | null>;
  offlineRef: RefObject<boolean>;
  savedRef: RefObject<OfflineAccount | null>;
  selectedWorkspaceRef: RefObject<string | null>;
  navigationRevision: RefObject<number>;
  setWorkspaceId: (id: string | null) => void;
  setNavigation: (request: ChatNavigationRequest | null) => void;
  setError: (error: string | null) => void;
  loadCatalogs: () => Promise<void>;
}) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [conversations, setConversations] = useState<HarnessConversation[]>([]);
  const [skills, setSkills] = useState<SelectableSkill[]>([]);
  const [loading, setLoading] = useState(true);
  /** Why the workspace list could not load; cleared by the next success. */
  const [workspacesError, setWorkspacesError] = useState<string | null>(null);
  const overviewGeneration = useRef(0);
  const lockedRef = useRef({ lockedWorkspaceId, initialSessionId });
  lockedRef.current = { lockedWorkspaceId, initialSessionId };

  useEffect(() => {
    overviewGeneration.current += 1;
    setConversations([]);
    setWorkspaces([]);
    setWorkspacesError(null);
    if (!client) setLoading(false);
    return () => {
      overviewGeneration.current += 1;
    };
  }, [client]);

  /** Offline: the saved lists, and the chat opened last when none is open. */
  const loadSavedOverview = async (
    requestGeneration: number,
  ): Promise<void> => {
    const account = savedRef.current;
    const [overview, chats] = await Promise.all([
      account?.loadOverview().catch(() => null) ?? null,
      account?.chats().catch(() => []) ?? [],
    ]);
    if (
      !mountedRef.current ||
      requestGeneration !== overviewGeneration.current ||
      !offlineRef.current
    )
      return;
    const fresher = new Map(
      (overview?.conversations ?? []).map((row) => [row.session_id, row]),
    );
    setWorkspaces(overview?.workspaces ?? []);
    setWorkspacesError(null);
    setConversations(
      savedConversations(
        chats.map((chat) => ({
          ...chat,
          conversation: chat.conversation
            ? (fresher.get(chat.sessionId) ?? chat.conversation)
            : null,
        })),
      ),
    );
    const locked = lockedRef.current.lockedWorkspaceId;
    const latest = chats.find(
      (chat) => chat.conversation && (!locked || chat.workspaceId === locked),
    );
    if (!selectedWorkspaceRef.current && latest) {
      selectedWorkspaceRef.current = latest.workspaceId;
      setWorkspaceId(latest.workspaceId);
      setNavigation({
        revision: ++navigationRevision.current,
        workspaceId: latest.workspaceId,
        sessionId: latest.sessionId,
      });
    }
    setError(null);
  };
  const loadSavedOverviewRef = useRef(loadSavedOverview);
  loadSavedOverviewRef.current = loadSavedOverview;

  const loadOverview = useCallback(
    async (background = false) => {
      if (!client || !mountedRef.current || clientRef.current !== client)
        return;
      const requestGeneration = ++overviewGeneration.current;
      if (!background) setLoading(true);
      try {
        if (offlineRef.current) {
          await loadSavedOverviewRef.current(requestGeneration);
          return;
        }
        const [ws, rows, loadedSkills] = await Promise.all([
          client.workspaces.list(),
          client.conversations.list(),
          client.skills.list(),
        ]);
        if (
          !mountedRef.current ||
          clientRef.current !== client ||
          requestGeneration !== overviewGeneration.current
        )
          return;
        setWorkspaces(ws);
        setWorkspacesError(null);
        setConversations(rows);
        setSkills(loadedSkills);
        void savedRef.current?.saveOverview(ws, rows).catch(() => undefined);
        const chosen = selectedWorkspaceRef.current;
        const locked = lockedRef.current.lockedWorkspaceId;
        let nextId: string | null;
        if (locked) {
          nextId = ws.some(
            (item) =>
              item.id === locked && !HIDDEN_WORKSPACE_STATES.has(item.status),
          )
            ? locked
            : null;
        } else {
          const fallback =
            ws.find((item) => isChatReady(item) && !item.has_active_session) ??
            ws.find((item) => !HIDDEN_WORKSPACE_STATES.has(item.status));
          nextId =
            chosen && ws.some((item) => item.id === chosen)
              ? chosen
              : (fallback?.id ?? null);
        }
        if (chosen !== nextId) {
          selectedWorkspaceRef.current = nextId;
          setWorkspaceId(nextId);
          if (nextId) {
            const selectedWorkspace = ws.find((item) => item.id === nextId)!;
            const revision = ++navigationRevision.current;
            // A locked chat opens the chat asked for, else the newest one.
            const workspaceRows = locked
              ? rows
                  .filter((row) => row.workspace_id === nextId)
                  .sort((a, b) =>
                    b.last_message_at.localeCompare(a.last_message_at),
                  )
              : [];
            const initialSession = locked
              ? (workspaceRows.find(
                  (row) =>
                    row.session_id === lockedRef.current.initialSessionId,
                )?.session_id ?? workspaceRows[0]?.session_id)
              : undefined;
            setNavigation(
              initialSession
                ? { revision, workspaceId: nextId, sessionId: initialSession }
                : {
                    revision,
                    workspaceId: nextId,
                    newChat: isChatReady(selectedWorkspace),
                  },
            );
          } else {
            navigationRevision.current += 1;
            setNavigation(null);
          }
        }
        setError(
          locked && !nextId
            ? "The workspace of this app is no longer available."
            : null,
        );
      } catch (cause) {
        if (
          mountedRef.current &&
          requestGeneration === overviewGeneration.current
        ) {
          setError(errorMessage(cause, "Could not load workspace data."));
          setWorkspacesError(
            errorMessage(cause, "Check your connection and try again."),
          );
        }
      } finally {
        if (
          mountedRef.current &&
          clientRef.current === client &&
          requestGeneration === overviewGeneration.current
        )
          // The latest request owns completion, even when a background refresh
          // superseded the initial load before it could clear the spinner.
          setLoading(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the refs and setters passed in are stable
    [client],
  );
  const loadOverviewRef = useRef(loadOverview);
  loadOverviewRef.current = loadOverview;
  const loadCatalogsRef = useRef(loadCatalogs);
  loadCatalogsRef.current = loadCatalogs;
  const refreshWorkspaces = useCallback(
    () => loadOverview(true),
    [loadOverview],
  );

  // Workspace and conversation changes reload the lists.
  const workspaceScopeKey = lockedWorkspaceId
    ? workspaces.some((item) => item.id === lockedWorkspaceId)
      ? lockedWorkspaceId
      : ""
    : workspaces
        .map((item) => item.id)
        .sort()
        .join("\0");
  useEffect(() => {
    if (!client) return;
    const releases = workspaceScopeKey
      ? workspaceScopeKey
          .split("\0")
          .map((id) => client.realtime.subscribeWorkspace(id))
      : [];
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        void loadOverviewRef.current(true);
      }, 180);
    };
    const onWorkspaceError = (event: {
      workspace_id: string;
      error: string;
    }) => {
      if (event.workspace_id === selectedWorkspaceRef.current)
        setError(event.error);
      schedule();
    };
    const detach = [
      client.realtime.on("harness.conversations_changed", schedule),
      client.realtime.on("workspace:status_changed", schedule),
      client.realtime.on("workspace:operation_changed", schedule),
      client.realtime.on("runner:online", schedule),
      client.realtime.on("runner:offline", schedule),
      client.realtime.on("workspace:error", onWorkspaceError),
      client.realtime.onReconnect(() => {
        schedule();
        void loadCatalogsRef.current();
      }),
    ];
    return () => {
      if (timer) clearTimeout(timer);
      detach.forEach((off) => {
        off();
      });
      releases.forEach((release) => {
        release();
      });
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `setError` and the refs are stable
  }, [client, workspaceScopeKey]);

  return {
    workspaces,
    setWorkspaces,
    conversations,
    skills,
    loading,
    workspacesError,
    loadOverview,
    loadOverviewRef,
    refreshWorkspaces,
  };
}

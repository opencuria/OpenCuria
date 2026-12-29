import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { OfflineAccount } from "../offline/offlineStore";
import { loadFailure } from "@opencuria/client/failures";
import { ExternalStore } from "../state/externalStore";
import type { ChatNavigator } from "./chatNavigator";
import {
  firstTarget,
  latestSavedChat,
  nextWorkspace,
  savedChatRows,
  type ChatLock,
} from "./workspaceSelection";

/** The account's lists as the chat screens show them. */
export interface OverviewState {
  workspaces: Workspace[];
  conversations: HarnessConversation[];
  skills: SelectableSkill[];
  loading: boolean;
  /** Why the workspace list could not load; cleared by the next success. */
  workspacesError: string | null;
}

/** What a load needs to know at the time it answers. */
export interface OverviewContext extends ChatLock {
  offline: boolean;
  saved: Pick<OfflineAccount, "loadOverview" | "chats" | "saveOverview"> | null;
}

/** The list requests of the REST client. */
export interface OverviewClient {
  workspaces: Pick<OpenCuriaClient["workspaces"], "list">;
  conversations: Pick<OpenCuriaClient["conversations"], "list">;
  skills: Pick<OpenCuriaClient["skills"], "list">;
}

interface OverviewParts {
  client: OverviewClient | null;
  navigator: ChatNavigator;
  /** Shows (or, with null, clears) the chat screen's error. */
  report: (error: string | null) => void;
}

const LOCKED_GONE = "The workspace of this app is no longer available.";

/** The lists saved on this device; what cannot be read counts as none. */
async function readSaved(account: OverviewContext["saved"]) {
  const [overview, chats] = await Promise.all([
    account?.loadOverview().catch(() => null) ?? null,
    account?.chats().catch(() => []) ?? [],
  ]);
  return { overview, chats };
}

/**
 * Workspaces, conversations and skills of one account, live from the server
 * or, offline, as saved on this device; read by React as an external store.
 * A load picks the workspace to show when none (or a gone one) is shown and
 * starts its navigation. Only the latest load answers, and only between
 * `start` and `stop`.
 */
export class WorkspaceOverviewStore extends ExternalStore<OverviewState> {
  private generation = 0;
  private active = false;

  constructor(private readonly parts: OverviewParts) {
    super({
      workspaces: [],
      conversations: [],
      skills: [],
      loading: parts.client !== null,
      workspacesError: null,
    });
  }

  start(): void {
    this.active = true;
  }

  stop(): void {
    this.active = false;
    this.generation += 1;
  }

  /** Changes the workspace list as it is, e.g. with a workspace just opened. */
  update = (change: (workspaces: Workspace[]) => Workspace[]): void => {
    this.set({ workspaces: change(this.getSnapshot().workspaces) });
  };

  /** Loads the lists; a background load keeps the list on screen meanwhile. */
  async load(
    context: () => OverviewContext,
    background = false,
  ): Promise<void> {
    const client = this.parts.client;
    if (!client || !this.active) return;
    const request = ++this.generation;
    if (!background) this.set({ loading: true });
    try {
      await (context().offline
        ? this.loadSaved(request, context)
        : this.loadLive(client, request, context));
    } catch (cause) {
      if (this.isCurrent(request)) this.fail(cause);
    } finally {
      // The latest request owns completion, even when a background refresh
      // superseded the initial load before it could clear the spinner.
      if (this.isCurrent(request)) this.set({ loading: false });
    }
  }

  private isCurrent(request: number): boolean {
    return this.active && request === this.generation;
  }

  private fail(cause: unknown): void {
    const failure = loadFailure(
      cause,
      "Could not load workspace data.",
      this.getSnapshot().workspaces.length > 0,
    );
    if (failure === null) return;
    this.parts.report(failure);
    this.set({ workspacesError: failure });
  }

  /** Offline: the saved lists, and the chat opened last when none is open. */
  private async loadSaved(
    request: number,
    context: () => OverviewContext,
  ): Promise<void> {
    const { overview, chats } = await readSaved(context().saved);
    if (!this.isCurrent(request) || !context().offline) return;
    this.set({
      workspaces: overview?.workspaces ?? [],
      workspacesError: null,
      conversations: savedChatRows(chats, overview),
    });
    const latest = latestSavedChat(chats, context().lockedWorkspaceId);
    const { navigator } = this.parts;
    if (!navigator.workspaceId && latest)
      navigator.show({
        workspaceId: latest.workspaceId,
        sessionId: latest.sessionId,
      });
    this.parts.report(null);
  }

  private async loadLive(
    client: OverviewClient,
    request: number,
    context: () => OverviewContext,
  ): Promise<void> {
    const [workspaces, conversations, skills] = await Promise.all([
      client.workspaces.list(),
      client.conversations.list(),
      client.skills.list(),
    ]);
    if (!this.isCurrent(request)) return;
    this.set({ workspaces, conversations, skills, workspacesError: null });
    const lock = context();
    void lock.saved
      ?.saveOverview(workspaces, conversations)
      .catch(() => undefined);
    const next = this.showNext(workspaces, conversations, lock);
    this.parts.report(lock.lockedWorkspaceId && !next ? LOCKED_GONE : null);
  }

  /** Shows the workspace the lists pick when it is not the one shown. */
  private showNext(
    workspaces: Workspace[],
    conversations: HarnessConversation[],
    lock: ChatLock,
  ): Workspace | null {
    const { navigator } = this.parts;
    const shown = navigator.workspaceId;
    const next = nextWorkspace(workspaces, shown, lock.lockedWorkspaceId);
    if (next?.id === shown || (!next && !shown)) return next;
    if (next) navigator.show(firstTarget(next, conversations, lock));
    else navigator.clear();
    return next;
  }
}

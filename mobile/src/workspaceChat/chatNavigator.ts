import type { NotificationTarget } from "../notifications/target";
import { ExternalStore } from "../state/externalStore";

/** Where a navigation goes: a chat, a new chat, or the workspace's chat list. */
export interface NavigationTarget {
  workspaceId: string;
  sessionId?: string;
  newChat?: boolean;
  notificationTarget?: NotificationTarget;
}

export interface ChatNavigationRequest extends NavigationTarget {
  revision: number;
}

/** The workspace on screen and the navigation that opens its chat. */
export interface NavigationState {
  workspaceId: string | null;
  navigation: ChatNavigationRequest | null;
  /** The revision of the navigation that completed last. */
  completedRevision: number;
}

/**
 * The chat navigation of one account, read by React as an external store.
 * Every navigation gets a new revision, so a result for an older one can be
 * recognized; the generation counts the user's navigations and `retire`, so
 * work started for another chat (an upload, a send) can see it is stale.
 */
export class ChatNavigator extends ExternalStore<NavigationState> {
  private revision = 0;
  private generationCount = 0;
  /** Where the chat on screen went since the navigation with this revision. */
  private moved: ChatNavigationRequest | null = null;

  constructor() {
    super({ workspaceId: null, navigation: null, completedRevision: 0 });
  }

  /** Changes with every requested navigation and with `retire`. */
  get generation(): number {
    return this.generationCount;
  }

  /** The workspace on screen. */
  get workspaceId(): string | null {
    return this.getSnapshot().workspaceId;
  }

  /** The latest navigation's revision; a stale async result compares against it. */
  get latestRevision(): number {
    return this.revision;
  }

  /** No navigation started after the one with this revision. */
  isLatest(revision: number): boolean {
    return revision === this.revision;
  }

  /** The user opens a chat: work started for the chat before is stale. */
  request(target: NavigationTarget): ChatNavigationRequest {
    this.generationCount += 1;
    return this.show(target);
  }

  /** The lists show a workspace's chat (work in flight stays current). */
  show(target: NavigationTarget): ChatNavigationRequest {
    const navigation = { ...target, revision: ++this.revision };
    this.set({ workspaceId: target.workspaceId, navigation });
    return navigation;
  }

  /** No workspace to show. */
  clear(): void {
    this.revision += 1;
    this.set({ workspaceId: null, navigation: null });
  }

  /**
   * The chat on screen changed without a navigation: into the one just created,
   * out of a deleted one. The latest navigation leads there when it runs again,
   * unless it leads elsewhere by now.
   */
  follow(from: string | null, to: string | null): void {
    const { navigation } = this.getSnapshot();
    if (!navigation) return;
    const { sessionId, workspaceId, revision } = this.destination(navigation);
    if ((sessionId ?? null) !== from) return;
    this.moved = to
      ? { workspaceId, revision, sessionId: to }
      : { workspaceId, revision, newChat: true };
  }

  /** Where the navigation leads by now. */
  destination(navigation: ChatNavigationRequest): ChatNavigationRequest {
    return this.moved?.revision === navigation.revision
      ? this.moved
      : navigation;
  }

  /** Records a finished navigation; false when a newer one replaced it. */
  complete(request: ChatNavigationRequest): boolean {
    if (!this.isLatest(request.revision)) return false;
    this.set({ completedRevision: request.revision });
    return true;
  }

  /** Starts the latest navigation again when it has not completed. */
  retry(): void {
    const { navigation, completedRevision } = this.getSnapshot();
    if (!navigation || navigation.revision === completedRevision) return;
    this.set({ navigation: { ...navigation, revision: ++this.revision } });
  }

  /** The account's screen goes away: work in flight is stale. */
  retire(): void {
    this.generationCount += 1;
  }
}

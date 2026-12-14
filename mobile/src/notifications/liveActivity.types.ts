import type { AgentActivitySnapshot } from "@opencuria/client/types/account";

/**
 * The Live Activities contract both platform variants of `liveActivity`
 * implement. The app's native code reports each activity's push token to the
 * server (`ActivityRelay` in `native.ts`), so handles carry none.
 */
export interface LiveActivityHandle {
  id: string;
  update(snapshot: AgentActivitySnapshot): Promise<void>;
  /** End and dismiss at once; the server ends it only when no row is left. */
  end(): Promise<void>;
}

export interface LiveActivities {
  available: boolean;
  instances(): Promise<LiveActivityHandle[]>;
  start(snapshot: AgentActivitySnapshot): Promise<LiveActivityHandle>;
  /**
   * The push-to-start token (iOS 17.2 and later), now and when it changes.
   * With it the server starts the activity, also while the app is closed.
   */
  onStartToken(listener: (token: string) => void): () => void;
}

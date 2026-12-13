import type { AgentActivitySnapshot } from "@opencuria/client/types/account";

/** The Live Activities contract both platform variants of `liveActivity` implement. */
export interface LiveActivityHandle {
  id: string;
  update(snapshot: AgentActivitySnapshot): Promise<void>;
  /** End and dismiss at once; the server ends it only when no row is left. */
  end(): Promise<void>;
  token(): Promise<string | null>;
  onToken(listener: (token: string) => void): () => void;
}

export interface LiveActivities {
  available: boolean;
  instances(): Promise<LiveActivityHandle[]>;
  start(snapshot: AgentActivitySnapshot): Promise<LiveActivityHandle>;
}

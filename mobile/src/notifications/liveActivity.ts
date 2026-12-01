import type { AgentActivitySnapshot } from "@opencuria/client/types/account";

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

/** Android has native notifications; Live Activities are an iOS feature. */
export const liveActivities: LiveActivities = {
  available: false,
  instances: async () => [],
  start: async () => {
    throw new Error("Live Activities require iOS.");
  },
};

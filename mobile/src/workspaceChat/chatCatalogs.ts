import type { AgentConfig } from "@opencuria/chat-core/harnessAgents";
import type {
  HarnessEngine,
  ProviderModel,
} from "@opencuria/chat-core/harnessModels";
import {
  recentModelEntries,
  recentModelInput,
  withRecentModel,
  type RecentModelEntry,
} from "@opencuria/chat-core/recentModels";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { ExternalStore } from "../state/externalStore";

/** Engines, model catalogs, agent defaults and recent models of an account. */
interface ChatCatalogState {
  engines: HarnessEngine[];
  models: ProviderModel[];
  engineModels: Record<string, ProviderModel[]>;
  agentConfigs: AgentConfig[];
  recentModels: RecentModelEntry[];
  catalogError: string | null;
}

/** The catalog requests of the harness API. */
export type CatalogClient = Pick<
  OpenCuriaClient["harness"],
  | "listEngines"
  | "listEngineModels"
  | "listAgentConfigs"
  | "listRecentModels"
  | "saveRecentModel"
>;

const EMPTY: ChatCatalogState = {
  engines: [],
  models: [],
  engineModels: {},
  agentConfigs: [],
  recentModels: [],
  catalogError: null,
};

const CATALOG_ERROR =
  "Some model settings are unavailable. Workspace chat and history are still available.";

interface ExternalCatalogs {
  catalogs: Record<string, ProviderModel[]>;
  /** At least one external engine's models failed to load. */
  failed: boolean;
}

/** The model catalogs of every engine except the native one. */
async function externalCatalogs(
  client: CatalogClient,
  engines: Promise<HarnessEngine[]>,
): Promise<ExternalCatalogs> {
  const external = (await engines).filter((engine) => engine.id !== "native");
  const results = await Promise.allSettled(
    external.map(async (engine) => {
      const entries = await client.listEngineModels(engine.id);
      return [engine.id, entries] as const;
    }),
  );
  return {
    catalogs: Object.fromEntries(
      results.flatMap((result) =>
        result.status === "fulfilled" ? [result.value] : [],
      ),
    ),
    failed: results.some((result) => result.status === "rejected"),
  };
}

function settled<T>(result: PromiseSettledResult<T>, fallback: T): T {
  return result.status === "fulfilled" ? result.value : fallback;
}

/**
 * Every catalog request at once; a failed one keeps what `previous` has, so a
 * bad connection changes no choice on screen.
 */
async function fetchCatalogs(
  client: CatalogClient,
  previous: ChatCatalogState,
): Promise<ChatCatalogState> {
  const engineRequest = client.listEngines();
  const results = await Promise.allSettled([
    engineRequest,
    client.listEngineModels("native"),
    externalCatalogs(client, engineRequest),
    client.listAgentConfigs(),
    client.listRecentModels().then(recentModelEntries),
  ]);
  const [engines, models, external, agentConfigs, recentModels] = results;
  const failed =
    results.some((result) => result.status === "rejected") ||
    (external.status === "fulfilled" && external.value.failed);
  return {
    engines: settled(engines, previous.engines),
    models: settled(models, previous.models),
    engineModels: {
      ...previous.engineModels,
      ...(external.status === "fulfilled" ? external.value.catalogs : {}),
    },
    agentConfigs: settled(agentConfigs, previous.agentConfigs),
    recentModels: settled(recentModels, previous.recentModels),
    catalogError: failed ? CATALOG_ERROR : null,
  };
}

/**
 * The catalogs of one client (none while signed out), read by React as an
 * external store. Answers to a request made before a newer one or before the
 * last `stop` are dropped; loading needs `start`.
 */
export class ChatCatalogStore extends ExternalStore<ChatCatalogState> {
  private generation = 0;
  /** The roots that show the catalogs. */
  private users = 0;

  constructor(private readonly client: CatalogClient | null) {
    super(EMPTY);
  }

  start(): void {
    this.users += 1;
  }

  stop(): void {
    this.users -= 1;
    if (!this.users) this.generation += 1;
  }

  async load(): Promise<void> {
    if (!this.client || !this.users) return;
    const request = ++this.generation;
    const previous = this.getSnapshot();
    const loaded = await fetchCatalogs(this.client, previous);
    if (request !== this.generation) return;
    // A message sent meanwhile is newer than the server's answer.
    const usedMeanwhile = this.getSnapshot().recentModels.filter(
      (entry) => !previous.recentModels.includes(entry),
    );
    this.set({
      ...loaded,
      recentModels: usedMeanwhile.reduceRight(
        withRecentModel,
        loaded.recentModels,
      ),
    });
  }

  /** A sent message used this model; failing to save it fails nothing else. */
  rememberModel(used: RecentModelEntry): void {
    if (!this.client) return;
    this.set({
      recentModels: withRecentModel(this.getSnapshot().recentModels, used),
    });
    this.client.saveRecentModel(recentModelInput(used)).catch(() => undefined);
  }
}

const shared = new WeakMap<CatalogClient, ChatCatalogStore>();

/**
 * The catalogs of a client, one store for every React root (OpenCuria and the
 * app companion), so a model used in one is the last used in the other.
 */
export function chatCatalogStore(
  client: CatalogClient | null,
): ChatCatalogStore {
  if (!client) return new ChatCatalogStore(null);
  let store = shared.get(client);
  if (!store) {
    store = new ChatCatalogStore(client);
    shared.set(client, store);
  }
  return store;
}

import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import type {
  CapturedImage,
  ImageDefinition,
  RunnerImageBuild,
} from "@opencuria/client/types/images";
import type { Credential } from "@opencuria/client/types/credentials";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Plugin } from "@opencuria/chat-core/plugins";
import type { Runner } from "@opencuria/client/types/runners";
import { errorText } from "./workspaceOperations";

/** Server catalogs the workspace forms choose from. */
export interface WorkspaceCatalog {
  runners: Runner[];
  plugins: Plugin[];
  credentials: Credential[];
  capturedImages: CapturedImage[];
  definitions: ImageDefinition[];
  buildsByDefinition: Record<string, RunnerImageBuild[]>;
  /** Plugins and credentials loaded; selections can be validated. */
  ready: boolean;
  loading: boolean;
  /** Plugins or credentials failed to load; saving is blocked until a retry. */
  error: string | null;
  /** Images or runners failed to load; creation may lack options. */
  imageError: string | null;
  reload: () => Promise<void>;
}

const EMPTY = {
  runners: [] as Runner[],
  plugins: [] as Plugin[],
  credentials: [] as Credential[],
  capturedImages: [] as CapturedImage[],
  definitions: [] as ImageDefinition[],
  buildsByDefinition: {} as Record<string, RunnerImageBuild[]>,
};

/** Defer a request so a synchronous failure rejects only its own result. */
function settle<T>(load: () => Promise<T>): Promise<T> {
  return Promise.resolve().then(load);
}

async function loadDefinitions(client: OpenCuriaClient): Promise<{
  definitions: ImageDefinition[];
  buildsByDefinition: Record<string, RunnerImageBuild[]>;
}> {
  const definitions = await client.images.listDefinitions();
  const pairs = await Promise.all(
    definitions.map(
      async (definition) =>
        [
          definition.id,
          await client.images.listRunnerBuilds(definition.id),
        ] as const,
    ),
  );
  return { definitions, buildsByDefinition: Object.fromEntries(pairs) };
}

type CatalogState = Omit<WorkspaceCatalog, "reload">;

const EMPTY_STATE: CatalogState = {
  ...EMPTY,
  ready: false,
  loading: false,
  error: null,
  imageError: null,
};

type Loaded<T> = PromiseSettledResult<T>;

function value<T>(result: Loaded<T>, fallback: T): T {
  return result.status === "fulfilled" ? result.value : fallback;
}

function failure(results: Loaded<unknown>[], fallback: string): string | null {
  const failed = results.find((result) => result.status === "rejected");
  return failed?.status === "rejected"
    ? errorText(failed.reason, fallback)
    : null;
}

/**
 * The catalogs of one client, read by React as an external store. Answers
 * to requests made before `invalidate` are dropped.
 */
class CatalogStore {
  private state = EMPTY_STATE;
  private generation = 0;
  private readonly listeners = new Set<() => void>();

  constructor(private readonly client: OpenCuriaClient) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): CatalogState => this.state;

  async reload(): Promise<void> {
    const client = this.client;
    const request = ++this.generation;
    this.set({ loading: true });
    const [runners, plugins, credentials, captured, definitions] =
      await Promise.allSettled([
        settle(() => client.runners.list()),
        settle(() => client.plugins.list()),
        settle(() => client.credentials.list()),
        settle(() => client.images.listCaptured()),
        settle(() => loadDefinitions(client)),
      ]);
    if (request !== this.generation) return;
    const images = value(definitions, {
      definitions: [],
      buildsByDefinition: {},
    });
    const error = failure(
      [plugins, credentials],
      "Could not load plugins and credentials.",
    );
    this.set({
      runners: value(runners, []),
      plugins: value(plugins, []),
      credentials: value(credentials, []),
      capturedImages: value(captured, []),
      definitions: images.definitions,
      buildsByDefinition: images.buildsByDefinition,
      error,
      imageError: failure(
        [runners, captured, definitions],
        "Could not load images and runners.",
      ),
      ready: !error,
      loading: false,
    });
  }

  invalidate(): void {
    this.generation += 1;
  }

  private set(change: Partial<CatalogState>): void {
    this.state = { ...this.state, ...change };
    for (const listener of [...this.listeners]) listener();
  }
}

/**
 * Loads runners, plugins, credentials and images while `active`, and again on
 * `reload()`. Results of an older client or request are discarded.
 */
export function useWorkspaceCatalog(
  client: OpenCuriaClient,
  active: boolean,
): WorkspaceCatalog {
  const store = useMemo(() => new CatalogStore(client), [client]);
  const state = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  );
  const reload = useCallback(() => store.reload(), [store]);
  useEffect(() => {
    if (active) void store.reload();
  }, [active, store]);
  useEffect(
    () => () => {
      store.invalidate();
    },
    [store],
  );
  return { ...state, reload };
}

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type RefObject,
} from "react";

import type { AgentConfig } from "@opencuria/chat-core/harnessAgents";
import type {
  HarnessEngine,
  ProviderModel,
} from "@opencuria/chat-core/harnessModels";
import type { OpenCuriaClient } from "@opencuria/client/client";

export interface RecentModel {
  model: string;
  effort: string;
  last_used_at: string;
}

/**
 * Engines, model catalogs, agent defaults and recent models of the account.
 * `loadCatalogs` ignores results of an older client or request.
 */
export function useChatCatalogs({
  client,
  mountedRef,
  clientRef,
  offlineRef,
}: {
  client: OpenCuriaClient | null;
  mountedRef: RefObject<boolean>;
  clientRef: RefObject<OpenCuriaClient | null>;
  offlineRef: RefObject<boolean>;
}) {
  const [engines, setEngines] = useState<HarnessEngine[]>([]);
  const [models, setModels] = useState<ProviderModel[]>([]);
  const [engineModels, setEngineModels] = useState<
    Record<string, ProviderModel[]>
  >({});
  const [agentConfigs, setAgentConfigs] = useState<AgentConfig[]>([]);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [recentModels, setRecentModels] = useState<RecentModel[]>([]);
  const catalogGeneration = useRef(0);

  useEffect(() => {
    catalogGeneration.current += 1;
    setCatalogError(null);
    setEngines([]);
    setModels([]);
    setEngineModels({});
    return () => {
      catalogGeneration.current += 1;
    };
  }, [client]);

  const loadCatalogs = useCallback(async () => {
    if (
      !client ||
      !mountedRef.current ||
      clientRef.current !== client ||
      offlineRef.current
    )
      return;
    const requestGeneration = ++catalogGeneration.current;
    const engineRequest = client.harness.listEngines();
    const results = await Promise.allSettled([
      engineRequest,
      client.harness.listEngineModels("native"),
      engineRequest.then(async (rows) => {
        const external = rows.filter((engine) => engine.id !== "native");
        const results = await Promise.allSettled(
          external.map(async (engine) => {
            const entries = await client.harness.listEngineModels(engine.id);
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
      }),
      client.harness.listAgentConfigs(),
      client.harness.listRecentModels(),
    ]);
    if (
      !mountedRef.current ||
      clientRef.current !== client ||
      requestGeneration !== catalogGeneration.current
    )
      return;
    const [
      engineResult,
      modelResult,
      externalResult,
      configResult,
      recentResult,
    ] = results;
    setEngines(engineResult.status === "fulfilled" ? engineResult.value : []);
    setModels(modelResult.status === "fulfilled" ? modelResult.value : []);
    setEngineModels(
      externalResult.status === "fulfilled"
        ? externalResult.value.catalogs
        : {},
    );
    setAgentConfigs(
      configResult.status === "fulfilled" ? configResult.value : [],
    );
    setRecentModels(
      recentResult.status === "fulfilled" ? recentResult.value : [],
    );
    setCatalogError(
      results.some((result) => result.status === "rejected") ||
        (externalResult.status === "fulfilled" && externalResult.value.failed)
        ? "Some model settings are unavailable. Workspace chat and history are still available."
        : null,
    );
  }, [client, mountedRef, clientRef, offlineRef]);

  /** Settings changed providers, models or agent defaults. */
  const reloadCatalogs = useCallback(() => {
    void loadCatalogs();
  }, [loadCatalogs]);

  return {
    engines,
    models,
    engineModels,
    agentConfigs,
    recentModels,
    catalogError,
    loadCatalogs,
    reloadCatalogs,
  };
}

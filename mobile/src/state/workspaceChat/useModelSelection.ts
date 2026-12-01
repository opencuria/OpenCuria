import { useEffect, useRef, useState } from "react";

import type {
  HarnessId,
  HarnessSession,
  HarnessSessionMode,
} from "@opencuria/chat-core/harness";
import type { AgentConfig } from "@opencuria/chat-core/harnessAgents";
import {
  harnessAgentDefaults,
  harnessSessionModels,
  resolveCatalogModel,
  snapEffort,
  type HarnessEngine,
  type ProviderModel,
} from "@opencuria/chat-core/harnessModels";
import type { OpenCuriaClient } from "@opencuria/client/client";
import {
  modelSheetEngines,
  type ModelSheetEngine,
} from "../../components/ModelSheet";

/**
 * Engine, mode, model, effort and skills of the composer. An open chat shows
 * its own; a new chat starts with the agent defaults until the user picks.
 */
export function useModelSelection({
  client,
  workspaceId,
  activeSessionId,
  activeSession,
  engines,
  models,
  engineModels,
  agentConfigs,
  onNewChatEngine,
}: {
  client: OpenCuriaClient | null;
  workspaceId: string | null;
  activeSessionId: string | null;
  activeSession: HarnessSession | null;
  engines: HarnessEngine[];
  models: ProviderModel[];
  engineModels: Record<string, ProviderModel[]>;
  agentConfigs: AgentConfig[];
  /** A new chat changed its engine; its draft follows it. */
  onNewChatEngine: (harnessId: HarnessId) => void;
}) {
  const [skillIds, setSkillIds] = useState<string[]>([]);
  const [mode, setMode] = useState<HarnessSessionMode>("build");
  const [harness, setHarness] = useState<HarnessId>("native");
  const [model, setModel] = useState("");
  const [effort, setEffort] = useState("");
  const selectionDirty = useRef(false);
  /** The next workspace change carries the new chat's model choice along. */
  const keepSelection = useRef(false);

  const catalogForEngine = (id: HarnessId) =>
    id === "native" ? models : (engineModels[id] ?? []);
  const modelsForEngine = harnessSessionModels(
    catalogForEngine(harness),
    harness,
    activeSessionId ? (activeSession?.model ?? "") : undefined,
  );
  const selectedModel = resolveCatalogModel(modelsForEngine, model);

  useEffect(() => {
    setSkillIds([]);
    selectionDirty.current = false;
  }, [client]);

  useEffect(() => {
    const keep = keepSelection.current;
    keepSelection.current = false;
    if (keep && !activeSessionId) return;
    selectionDirty.current = false;
    if (activeSession) {
      setMode(activeSession.mode);
      setHarness(activeSession.harness_id);
      setModel(activeSession.model ?? "");
      setEffort(activeSession.reasoning_effort ?? "");
      setSkillIds(activeSession.skill_ids ?? []);
    } else {
      setModel("");
      setEffort("");
    }
  }, [
    activeSessionId,
    workspaceId,
    activeSession?.model,
    activeSession?.reasoning_effort,
    activeSession?.mode,
    activeSession?.harness_id,
  ]);

  useEffect(() => {
    if (activeSessionId || selectionDirty.current) return;
    const defaults = harnessAgentDefaults(harness, mode, {
      engines,
      agentConfigs,
      models: catalogForEngine(harness),
    });
    setModel(defaults.model);
    setEffort(defaults.effort);
  }, [
    activeSessionId,
    workspaceId,
    agentConfigs,
    harness,
    engineModels,
    models,
    engines,
    mode,
  ]);

  const selectMode = (next: HarnessSessionMode) => {
    setMode(next);
    if (harness !== "native" || selectionDirty.current) return;
    const config = agentConfigs.find((item) => item.agent === next);
    const nextModel =
      modelsForEngine.find((item) => item.id === config?.model) ??
      modelsForEngine[0];
    setModel(nextModel?.id ?? "");
    setEffort(snapEffort(nextModel, config?.effort ?? ""));
  };
  /** An agent is an engine and mode pair, as in the webapp composer. */
  const selectAgent = (next: HarnessId, nextMode: HarnessSessionMode) => {
    if (next === harness) {
      selectMode(nextMode);
      return;
    }
    if (
      activeSessionId ||
      (next !== "native" &&
        !engines.find((engine) => engine.id === next)?.connected)
    )
      return;
    selectionDirty.current = false;
    // The draft on screen stays, as in the webapp.
    onNewChatEngine(next);
    setHarness(next);
    setMode(nextMode);
    const defaults = harnessAgentDefaults(next, nextMode, {
      engines,
      agentConfigs,
      models: catalogForEngine(next),
    });
    setModel(defaults.model);
    setEffort(defaults.effort);
  };
  const selectModel = (next: string) => {
    if (!modelsForEngine.some((item) => item.id === next)) return;
    selectionDirty.current = true;
    setModel(next);
    setEffort(snapEffort(resolveCatalogModel(modelsForEngine, next), effort));
  };
  const selectEffort = (value: string) => {
    selectionDirty.current = true;
    setEffort(value);
  };
  // A chat keeps its engine; only a new chat offers every engine.
  const engineOptions: ModelSheetEngine[] = modelSheetEngines(
    engines.filter((item) => !activeSessionId || item.id === harness),
  );

  return {
    skillIds,
    setSkillIds,
    mode,
    setMode,
    harness,
    model,
    effort,
    selectedModel,
    modelsForEngine,
    engineOptions,
    keepSelection,
    selectAgent,
    selectModel,
    selectEffort,
  };
}

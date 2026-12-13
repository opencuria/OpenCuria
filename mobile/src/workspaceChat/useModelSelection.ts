import {
  useCallback,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";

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
import {
  modelSheetEngines,
  type ModelSheetEngine,
} from "../components/ModelSheet";

/** The composer's choice; `dirty` once the user picked a model or effort. */
interface Selection {
  mode: HarnessSessionMode;
  harness: HarnessId;
  model: string;
  effort: string;
  skillIds: string[];
  dirty: boolean;
}

const INITIAL: Selection = {
  mode: "build",
  harness: "native",
  model: "",
  effort: "",
  skillIds: [],
  dirty: false,
};

interface ModelSelectionInput {
  /** Changes with the account; skills and picks start over. */
  client: object | null;
  workspaceId: string | null;
  activeSessionId: string | null;
  activeSession: HarnessSession | null;
  engines: HarnessEngine[];
  models: ProviderModel[];
  engineModels: Record<string, ProviderModel[]>;
  agentConfigs: AgentConfig[];
  /** A new chat changed its engine; its draft follows it. */
  onNewChatEngine: (harnessId: HarnessId) => void;
}

/** An open chat shows its own choice; a new chat keeps engine and mode. */
function followSession(
  current: Selection,
  session: HarnessSession | null,
): Selection {
  if (!session) return { ...current, model: "", effort: "", dirty: false };
  return {
    mode: session.mode,
    harness: session.harness_id,
    model: session.model,
    effort: session.reasoning_effort,
    skillIds: session.skill_ids,
    dirty: false,
  };
}

/** What the composer follows: the chat on screen and its stored choice. */
function followKey({
  workspaceId,
  activeSessionId,
  activeSession,
}: ModelSelectionInput): string {
  return JSON.stringify([
    workspaceId,
    activeSessionId,
    activeSession?.model,
    activeSession?.reasoning_effort,
    activeSession?.mode,
    activeSession?.harness_id,
  ]);
}

/**
 * The selection state, started over for another account and following the
 * chat on screen; `carry` keeps a new chat's choice for its next workspace.
 */
function useSelectionState(input: ModelSelectionInput) {
  const [selection, setSelection] = useState(() =>
    followSession(INITIAL, input.activeSession),
  );
  const [client, setClient] = useState(input.client);
  const [followed, setFollowed] = useState(() => followKey(input));
  const [carried, setCarried] = useState(false);
  if (client !== input.client) {
    setClient(input.client);
    setSelection((current) => ({ ...current, skillIds: [], dirty: false }));
  }
  const key = followKey(input);
  if (followed !== key) {
    setFollowed(key);
    setCarried(false);
    if (!carried || input.activeSessionId)
      setSelection((current) => followSession(current, input.activeSession));
  }
  const carry = useCallback(() => {
    setCarried(true);
  }, []);
  const setMode = useCallback((next: HarnessSessionMode) => {
    setSelection((current) => ({ ...current, mode: next }));
  }, []);
  const setSkillIds = useCallback((next: SetStateAction<string[]>) => {
    setSelection((current) => ({
      ...current,
      skillIds: typeof next === "function" ? next(current.skillIds) : next,
    }));
  }, []);
  return { selection, setSelection, carry, setMode, setSkillIds };
}

/** What the pick handlers work with. */
interface PickContext {
  input: ModelSelectionInput;
  harness: HarnessId;
  model: string;
  effort: string;
  modelsForEngine: ProviderModel[];
  /** "Agent default" (an empty model) is a choice. */
  followsAgentDefault: boolean;
  setMode: (next: HarnessSessionMode) => void;
  setSelection: Dispatch<SetStateAction<Selection>>;
}

/** The user picks an agent, a model or an effort in the model sheet. */
function pickHandlers({
  input,
  harness,
  model,
  effort,
  modelsForEngine,
  followsAgentDefault,
  setMode,
  setSelection,
}: PickContext) {
  /** An agent is an engine and mode pair, as in the webapp composer. */
  const selectAgent = (next: HarnessId, nextMode: HarnessSessionMode) => {
    if (next === harness) {
      setMode(nextMode);
      return;
    }
    const engine = input.engines.find((item) => item.id === next);
    if (input.activeSessionId || (next !== "native" && !engine?.connected))
      return;
    // The draft on screen stays, as in the webapp.
    input.onNewChatEngine(next);
    setSelection((current) => ({
      ...current,
      harness: next,
      mode: nextMode,
      dirty: false,
    }));
  };
  /** A catalog model, or "" (the agent default with its effort) where offered. */
  const selectModel = (next: string) => {
    const offered = next
      ? modelsForEngine.some((item) => item.id === next)
      : followsAgentDefault;
    if (!offered) return;
    const nextEffort = next
      ? snapEffort(resolveCatalogModel(modelsForEngine, next), effort)
      : "";
    setSelection((current) => ({
      ...current,
      model: next,
      effort: nextEffort,
      dirty: true,
    }));
  };
  const selectEffort = (value: string) => {
    setSelection((current) => ({
      ...current,
      model,
      effort: value,
      dirty: true,
    }));
  };
  return { selectAgent, selectModel, selectEffort };
}

/**
 * Engine, mode, model, effort and skills of the composer. An open chat shows
 * its own; a new chat follows the agent defaults until the user picks.
 */
export function useModelSelection(input: ModelSelectionInput) {
  const { activeSessionId, activeSession, engines, agentConfigs } = input;
  const state = useSelectionState(input);
  const { selection, carry, setMode, setSkillIds } = state;
  const { harness, mode } = selection;
  const catalogForEngine = (id: HarnessId) =>
    id === "native" ? input.models : (input.engineModels[id] ?? []);
  const modelsForEngine = harnessSessionModels(
    catalogForEngine(harness),
    harness,
    activeSessionId ? (activeSession?.model ?? "") : undefined,
  );
  // A new chat shows the agent defaults until the user picks.
  const { model, effort } =
    activeSessionId || selection.dirty
      ? selection
      : harnessAgentDefaults(harness, mode, {
          engines,
          agentConfigs,
          models: catalogForEngine(harness),
        });
  // A chat stored without a model (a scheduled run) runs on its agent's
  // default; it keeps doing so until the user picks a model.
  const followsAgentDefault = Boolean(
    activeSessionId && activeSession && !activeSession.model.trim(),
  );
  const picks = pickHandlers({
    input,
    harness,
    model,
    effort,
    modelsForEngine,
    followsAgentDefault,
    setMode,
    setSelection: state.setSelection,
  });
  // A chat keeps its engine; only a new chat offers every engine.
  const engineOptions: ModelSheetEngine[] = modelSheetEngines(
    engines.filter((item) => !activeSessionId || item.id === harness),
  );

  return {
    skillIds: selection.skillIds,
    setSkillIds,
    mode,
    setMode,
    harness,
    model,
    effort,
    selectedModel: resolveCatalogModel(modelsForEngine, model),
    modelsForEngine,
    followsAgentDefault,
    engineOptions,
    /** The next workspace change keeps the new chat's model choice. */
    carrySelection: carry,
    ...picks,
  };
}

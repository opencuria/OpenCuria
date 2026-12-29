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
  isHarnessEngineAvailable,
  resolveCatalogModel,
  snapEffort,
  type HarnessEngine,
  type ProviderModel,
} from "@opencuria/chat-core/harnessModels";
import {
  lastUsedSelection,
  recentModelChoice,
  type RecentModelEntry,
} from "@opencuria/chat-core/recentModels";
import {
  modelSheetEngines,
  type ModelSheetEngine,
} from "../components/ModelSheet";

/** The agent (engine and mode) and the model a message runs with. */
interface RunChoice {
  mode: HarnessSessionMode;
  harness: HarnessId;
  model: string;
  effort: string;
}

/** The composer's choice and what of a new chat's the user picked. */
interface Selection extends RunChoice {
  /** Picked for the next message; sending takes them along. */
  skillIds: string[];
  /** An agent comes with its default model, a model with its agent. */
  picked: "nothing" | "agent" | "model";
}

const INITIAL: Selection = {
  mode: "build",
  harness: "native",
  model: "",
  effort: "",
  skillIds: [],
  picked: "nothing",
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
  /** Recently used models, newest first. */
  recentModels: RecentModelEntry[];
}

/** An open chat shows its own choice; a new chat starts without a pick. */
function followSession(
  current: Selection,
  session: HarnessSession | null,
): Selection {
  if (!session) return { ...current, model: "", effort: "", picked: "nothing" };
  return {
    ...current,
    mode: session.mode,
    harness: session.harness_id,
    model: session.model,
    effort: session.reasoning_effort,
    picked: "nothing",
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

/** The chat on screen; skills picked for its next message stay with it. */
function chatKey({ workspaceId, activeSessionId }: ModelSelectionInput) {
  return JSON.stringify([workspaceId, activeSessionId]);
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
  const [shownChat, setShownChat] = useState(() => chatKey(input));
  const [carried, setCarried] = useState(false);
  if (client !== input.client) {
    setClient(input.client);
    setSelection((current) => ({
      ...current,
      skillIds: [],
      picked: "nothing",
    }));
  }
  const key = followKey(input);
  const chat = chatKey(input);
  if (followed !== key) {
    setFollowed(key);
    setShownChat(chat);
    setCarried(false);
    if (!carried || input.activeSessionId)
      setSelection((current) => ({
        ...followSession(current, input.activeSession),
        skillIds: shownChat === chat ? current.skillIds : [],
      }));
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

function engineCatalog(
  { models, engineModels }: ModelSelectionInput,
  harness: HarnessId,
): ProviderModel[] {
  return harness === "native" ? models : (engineModels[harness] ?? []);
}

/** The choice on screen. */
interface ShownChoice extends RunChoice {
  /** The model is a choice of its own, not its agent's default. */
  ownModel: boolean;
}

function ownChoice({ mode, harness, model, effort }: Selection): ShownChoice {
  return { mode, harness, model, effort, ownModel: true };
}

/**
 * A new chat starts with the last used selection, as in the webapp, or with
 * its agent's defaults, until the user picks.
 */
function newChatChoice(
  input: ModelSelectionInput,
  selection: Selection,
): ShownChoice {
  const { mode, harness, picked } = selection;
  if (picked === "model") return ownChoice(selection);
  const last =
    picked === "nothing"
      ? lastUsedSelection(input.recentModels, input.engines)
      : undefined;
  const agent = {
    harness: last?.harnessId ?? harness,
    mode: last?.mode ?? mode,
  };
  const models = engineCatalog(input, agent.harness);
  const remembered = last && recentModelChoice(last, models);
  if (remembered) return { ...agent, ...remembered, ownModel: true };
  const defaults = harnessAgentDefaults(agent.harness, agent.mode, {
    engines: input.engines,
    agentConfigs: input.agentConfigs,
    models,
  });
  return { ...agent, ...defaults, ownModel: false };
}

/** What the pick handlers work with. */
interface PickContext {
  input: ModelSelectionInput;
  shown: ShownChoice;
  modelsForEngine: ProviderModel[];
  /** "Agent default" (an empty model) is a choice. */
  followsAgentDefault: boolean;
  setSelection: Dispatch<SetStateAction<Selection>>;
}

/**
 * The user picks an agent, a model or an effort in the model sheet; what else
 * is on screen stays.
 */
function pickHandlers({
  input,
  shown,
  modelsForEngine,
  followsAgentDefault,
  setSelection,
}: PickContext) {
  const { ownModel, ...choice } = shown;
  const pickModel = (model: string, effort: string) => {
    setSelection((current) => ({
      ...current,
      ...choice,
      model,
      effort,
      picked: "model",
    }));
  };
  /** An agent is an engine and mode pair, as in the webapp composer. */
  const selectAgent = (harness: HarnessId, mode: HarnessSessionMode) => {
    const sameEngine = harness === choice.harness;
    if (
      !sameEngine &&
      (input.activeSessionId ||
        !isHarnessEngineAvailable(harness, input.engines))
    )
      return;
    setSelection((current) => ({
      ...current,
      ...choice,
      harness,
      mode,
      picked: sameEngine && ownModel ? "model" : "agent",
    }));
  };
  /** A catalog model, or "" (the agent default with its effort) where offered. */
  const selectModel = (next: string) => {
    const offered = next
      ? modelsForEngine.some((item) => item.id === next)
      : followsAgentDefault;
    if (!offered) return;
    pickModel(
      next,
      next
        ? snapEffort(resolveCatalogModel(modelsForEngine, next), choice.effort)
        : "",
    );
  };
  const selectEffort = (value: string) => {
    pickModel(choice.model, value);
  };
  return { selectAgent, selectModel, selectEffort };
}

/**
 * Engine, mode, model, effort and skills of the composer. An open chat shows
 * its own; a new chat starts with the last used selection. Skills always start
 * empty: they go with the next message.
 */
export function useModelSelection(input: ModelSelectionInput) {
  const { activeSessionId, activeSession, engines } = input;
  const state = useSelectionState(input);
  const { selection, carry, setMode, setSkillIds } = state;
  const shown: ShownChoice = activeSessionId
    ? ownChoice(selection)
    : newChatChoice(input, selection);
  const { harness, mode, model, effort } = shown;
  const modelsForEngine = harnessSessionModels(
    engineCatalog(input, harness),
    harness,
    activeSessionId ? (activeSession?.model ?? "") : undefined,
  );
  // A chat stored without a model (a scheduled run) runs on its agent's
  // default; it keeps doing so until the user picks a model.
  const followsAgentDefault = Boolean(
    activeSessionId && activeSession && !activeSession.model.trim(),
  );
  const picks = pickHandlers({
    input,
    shown,
    modelsForEngine,
    followsAgentDefault,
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

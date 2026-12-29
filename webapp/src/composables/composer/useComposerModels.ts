/**
 * Engine, mode, model and effort selection of the chat composer: loads the
 * engine catalog, applies agent and engine defaults and restores the last
 * selection on new-chat surfaces.
 */
import { computed, ref, watch, type ComputedRef, type Ref } from 'vue'
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import {
  harnessEngineDefaults,
  harnessEngineLabel,
  harnessSessionModels,
  isHarnessEngineAvailable,
  resolveCatalogModel,
  snapEffort,
  type HarnessEngine,
  type ProviderModel,
} from '@opencuria/chat-core/harnessModels'
import {
  lastUsedSelection,
  recentModelChoice,
  type RecentModelEntry,
} from '@opencuria/chat-core/recentModels'
import { OPEN_SETTINGS_EVENT } from '@/lib/settingsTabs'
import { ApiRequestError } from '@opencuria/client/api'
import { loadEngineModelsCached, providerCatalogContext } from '@/services/providerCatalog'
import {
  loadRecentModels,
  recentCatalogModels,
  recentEffortFor,
  useRecentModels,
} from '@/services/recentModels'
import { HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, listHarnessEngines } from '@/services/harness.api'
import { onReconnect } from '@/services/socket'
import { useAuthStore } from '@/stores/auth'
import { useHarnessStore } from '@/stores/harness'

export interface ComposerSelectionProps {
  workspaceId?: string | undefined
  sessionId?: string | null | undefined
  model?: string | undefined
  effort?: string | undefined
  mode?: HarnessSessionMode | undefined
  harnessId?: HarnessId | undefined
  engineLocked?: boolean | undefined
  restoreLastSelection?: boolean | undefined
  sessionModel?: string | undefined
}

/** The composer's draft text and its per-engine cache. */
export interface ComposerDraft {
  prompt: Ref<string>
  load(): string
  /** Take `text` along to another engine; returns the draft there. */
  moveToEngine(engine: HarnessId, text: string): string
}

/** Selection changes reported to the parent (`update:*` events). */
export interface ComposerSelectionEvents {
  model(value: string): void
  effort(value: string): void
  mode(value: HarnessSessionMode): void
  harnessId(value: HarnessId): void
}

/**
 * Open provider settings via a window event, without router navigation.
 * AppLayout hosts the dialog globally; the `/?settings=` deep link still supports
 * redirects. Banner clicks cannot interrupt navigation or trigger a replace loop.
 */
export function openProviderSettings(): void {
  window.dispatchEvent(new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { tab: 'provider' } }))
}

/** What the composable works with: its props, the scheduled-task flag, draft and events. */
interface SelectionContext {
  props: Readonly<ComposerSelectionProps>
  isScheduledTask: ComputedRef<boolean>
  draft: ComposerDraft
  emit: ComposerSelectionEvents
}

/** Bookkeeping that is not rendered: generations, revisions and pending restores. */
interface SelectionFlags {
  applyingDefaults: boolean
  applyEngineDefaultsAfterCatalog: boolean
  modelRequestGeneration: number
  /** Bumped by every selection the user or the parent makes; loads apply only on the same revision. */
  selectionRevision: number
  catalogContext: string
  restoreSelectionPending: boolean
  restoredSelection: RecentModelEntry | undefined
}

/** One catalog load: what it saw at its start, and whether it still counts. */
interface CatalogLoad {
  engineId: HarnessId
  revision: number
  promptBeforeLoad: string
  /** The server did not tell which engines are connected. */
  enginesUnknown: boolean
  isCurrent: () => boolean
}

function canRestoreSelection(ctx: SelectionContext): boolean {
  const { props } = ctx
  return (
    Boolean(props.restoreLastSelection) &&
    !props.sessionId &&
    !props.engineLocked &&
    !ctx.isScheduledTask.value
  )
}

/** The signed-in user and organization the catalog belongs to. */
function identityKey(): string {
  const auth = useAuthStore()
  return `${String(auth.user?.id ?? '')}:${auth.activeOrganizationId ?? ''}`
}

function createSelectionState(ctx: SelectionContext) {
  const { props } = ctx
  const harness = useHarnessStore()
  const localMode = ref<HarnessSessionMode>(props.mode ?? 'build')
  const localHarnessId = ref<HarnessId>(props.harnessId ?? 'native')
  const localModel = ref(props.model ?? '')
  const localEffort = ref(props.effort ?? '')
  const engineCatalog = ref<ProviderModel[]>([])
  const engines = ref<HarnessEngine[]>([])
  const lockedModel = () =>
    props.sessionModel ?? harness.sessions.find((s) => s.id === props.sessionId)?.model ?? ''
  const modelLoading = ref(true)
  /** The engine has no models to offer, or its provider refuses to name them. */
  const providerMissing = ref(false)
  /** The server did not answer the last load completely; a reconnect loads again. */
  const loadIncomplete = ref(false)
  const catalog = computed(() =>
    harnessSessionModels(
      engineCatalog.value,
      localHarnessId.value,
      props.engineLocked ? lockedModel() : undefined,
    ),
  )
  /**
   * A chat stored without a model (a scheduled run, an API chat) runs on its
   * agent's default; the composer keeps it that way until the user picks one.
   */
  const followsAgentDefault = computed(
    () =>
      !ctx.isScheduledTask.value &&
      Boolean(props.sessionId) &&
      props.sessionModel !== undefined &&
      !props.sessionModel.trim(),
  )
  /** The composer offers "Agent default" (an empty model) as a choice. */
  const offersAgentDefault = computed(() => ctx.isScheduledTask.value || followsAgentDefault.value)
  const flags: SelectionFlags = {
    applyingDefaults: false,
    applyEngineDefaultsAfterCatalog: false,
    modelRequestGeneration: 0,
    selectionRevision: 0,
    catalogContext: '',
    restoreSelectionPending: canRestoreSelection(ctx),
    restoredSelection: undefined,
  }

  function engineUnavailable(id: HarnessId): boolean {
    return !isHarnessEngineAvailable(id, engines.value)
  }

  /** Set the model and effort and report both to the parent. */
  function choose(model: string, effort: string): void {
    localModel.value = model
    localEffort.value = effort
    ctx.emit.model(model)
    ctx.emit.effort(effort)
  }

  /** Drop a last selection that is still to be restored or applied. */
  function forgetRestore(): void {
    flags.restoreSelectionPending = false
    flags.restoredSelection = undefined
  }

  return {
    ctx,
    harness,
    localMode,
    localHarnessId,
    localModel,
    localEffort,
    engineCatalog,
    engines,
    catalog,
    followsAgentDefault,
    offersAgentDefault,
    flags,
    recentEntries: useRecentModels().entries,
    modelLoading,
    loadIncomplete,
    providerMissing,
    /** No model to offer because they could not be loaded, not because there is none. */
    modelsUnavailable: computed(
      () =>
        loadIncomplete.value &&
        !modelLoading.value &&
        !providerMissing.value &&
        catalog.value.length === 0,
    ),
    engineUnavailable,
    choose,
    forgetRestore,
  }
}

type SelectionState = ReturnType<typeof createSelectionState>

/** A mode's agent default; without one a new chat falls back to the first listed model. */
function modeDefaults(state: SelectionState, mode: HarnessSessionMode) {
  const configured = state.harness.agentDefault(mode)
  // Without an agent default a new chat starts on the first listed model, as
  // on mobile, so a connected provider is enough to send the first prompt.
  const fallback =
    configured.model || state.ctx.props.sessionId ? undefined : state.catalog.value[0]
  return fallback ? { model: fallback.id, effort: configured.effort } : configured
}

/**
 * Agent defaults of a mode on the native engine, never where "Agent default"
 * is a choice (scheduled tasks, chats without a model): those keep it empty.
 */
function applyModeDefaults(
  state: SelectionState,
  mode: HarnessSessionMode,
  opts: { resetDirty?: boolean } = {},
): void {
  const { harness, catalog, flags } = state
  const defaults = modeDefaults(state, mode)
  if (state.offersAgentDefault.value || state.localHarnessId.value !== 'native') return
  if (!defaults.model && !defaults.effort) return
  flags.applyingDefaults = true
  try {
    const catalogModel = resolveCatalogModel(catalog.value, defaults.model)
    state.choose(
      defaults.model,
      catalogModel ? snapEffort(catalogModel, defaults.effort) : defaults.effort,
    )
  } finally {
    flags.applyingDefaults = false
  }
  if (opts.resetDirty) harness.composerDirty = false
}

/**
 * Restore the last selection of a new chat once its catalog loaded. Returns
 * true when the remembered engine differs: the catalog then loads again for it.
 */
function restoreRecentEngine(
  state: SelectionState,
  load: CatalogLoad,
  reload: () => void,
): boolean {
  const { ctx, flags } = state
  if (!flags.restoreSelectionPending || load.revision !== flags.selectionRevision) return false
  flags.restoreSelectionPending = false
  const recent = lastUsedSelection(state.recentEntries.value, state.engines.value)
  if (!recent) return false
  flags.restoredSelection = recent
  state.localMode.value = recent.mode
  ctx.emit.mode(state.localMode.value)
  if (recent.harnessId === load.engineId) return false
  const { draft } = ctx
  // What was typed or came back since the load began goes on with the engine.
  const draftChanged = draft.prompt.value !== load.promptBeforeLoad
  if (draftChanged) draft.prompt.value = draft.moveToEngine(recent.harnessId, draft.prompt.value)
  state.localHarnessId.value = recent.harnessId
  ctx.emit.harnessId(recent.harnessId)
  state.choose('', '')
  if (!draftChanged) draft.prompt.value = draft.load()
  flags.applyEngineDefaultsAfterCatalog = true
  reload()
  return true
}

/** The remembered model of a restored selection, if the loaded catalog has it. */
function applyRestoredModel(
  state: SelectionState,
  load: CatalogLoad,
  models: ProviderModel[],
): void {
  const { flags } = state
  const restored = flags.restoredSelection
  if (!restored || load.revision !== flags.selectionRevision) return
  const remembered = recentModelChoice(restored, models)
  if (remembered) {
    state.choose(remembered.model, remembered.effort)
    flags.applyEngineDefaultsAfterCatalog = false
    state.harness.markComposerDirty()
  }
  flags.restoredSelection = undefined
}

/** An external engine's starting model and effort; Codex resumes the last used ones. */
function engineDefaultChoice(
  engineId: HarnessId,
  models: ProviderModel[],
  engines: HarnessEngine[],
): { model: string; effort: string } {
  const defaults = harnessEngineDefaults(engineId, engines)
  const codex = engineId === 'codex'
  const remembered = codex ? recentCatalogModels(models)[0] : undefined
  const model = remembered ?? models.find((item) => item.id === defaults.model) ?? models[0]
  const modelId = model?.id ?? defaults.model
  const effort = (codex ? recentEffortFor(modelId) : '') || defaults.effort
  return { model: modelId, effort: model ? snapEffort(model, effort) : effort }
}

/** External engines start on their default model unless the user chose meanwhile. */
function applyEngineDefaults(
  state: SelectionState,
  load: CatalogLoad,
  models: ProviderModel[],
): void {
  const { ctx, flags } = state
  if (load.engineId === 'native' || ctx.props.engineLocked) return
  if (load.revision !== flags.selectionRevision) return
  if (!flags.applyEngineDefaultsAfterCatalog && state.localModel.value) return
  const { model, effort } = engineDefaultChoice(load.engineId, models, state.engines.value)
  state.choose(model, effort)
  flags.applyEngineDefaultsAfterCatalog = false
}

/** Native mode defaults once the load settled, unless the user or parent chose already. */
function applyNativeDefaultsAfterLoad(state: SelectionState): void {
  const { ctx, flags, harness } = state
  if (state.localHarnessId.value !== 'native') return
  if (flags.applyEngineDefaultsAfterCatalog) {
    applyModeDefaults(state, state.localMode.value, { resetDirty: true })
    flags.applyEngineDefaultsAfterCatalog = false
  }
  const { props } = ctx
  if (ctx.isScheduledTask.value || harness.composerDirty || props.model || props.effort) return
  applyModeDefaults(state, state.localMode.value, { resetDirty: true })
}

/** Engine catalog loads: the newest load for the current engine and identity wins. */
function createCatalogLoader(state: SelectionState) {
  const { ctx, flags, engineCatalog } = state

  function beginLoad(): CatalogLoad {
    state.modelLoading.value = true
    state.providerMissing.value = false
    const requestGeneration = ++flags.modelRequestGeneration
    const currentContext = () => `${identityKey()}:${providerCatalogContext()}`
    const context = currentContext()
    const engineId = state.localHarnessId.value
    const nextCatalogContext = `${engineId}:${context}`
    if (flags.catalogContext !== nextCatalogContext) engineCatalog.value = []
    flags.catalogContext = nextCatalogContext
    return {
      engineId,
      revision: flags.selectionRevision,
      promptBeforeLoad: ctx.draft.prompt.value,
      enginesUnknown: false,
      isCurrent: () =>
        requestGeneration === flags.modelRequestGeneration &&
        engineId === state.localHarnessId.value &&
        context === currentContext(),
    }
  }

  async function fetchCatalog(load: CatalogLoad): Promise<ProviderModel[]> {
    const { engineId } = load
    const [models] = await Promise.all([
      loadEngineModelsCached(engineId),
      listHarnessEngines().then(
        (rows) => {
          if (load.isCurrent()) state.engines.value = rows
        },
        () => {
          load.enginesUnknown = true
        },
      ),
      engineId !== 'claude' || flags.restoreSelectionPending
        ? loadRecentModels()
        : Promise.resolve([]),
    ])
    return models
  }

  /** Apply a loaded catalog; true when a restored engine started another load. */
  async function applyCatalog(load: CatalogLoad, models: ProviderModel[]): Promise<boolean> {
    engineCatalog.value = models
    state.loadIncomplete.value = load.enginesUnknown
    if (restoreRecentEngine(state, load, () => void loadProviderModels())) return true
    applyRestoredModel(state, load, models)
    state.providerMissing.value =
      state.catalog.value.length === 0 ||
      (!load.enginesUnknown && state.engineUnavailable(load.engineId))
    applyEngineDefaults(state, load, models)
    if (state.localHarnessId.value === 'native' && !ctx.isScheduledTask.value) {
      await state.harness.loadAgentConfigs()
    }
    return false
  }

  async function loadProviderModels(): Promise<void> {
    const load = beginLoad()
    try {
      const models = await fetchCatalog(load)
      if (!load.isCurrent()) return
      if (await applyCatalog(load, models)) return
    } catch (e: unknown) {
      if (!load.isCurrent()) return
      state.loadIncomplete.value = true
      // The account of an external engine may need the user; OpenCuria's own providers do not.
      state.providerMissing.value =
        load.engineId !== 'native' && e instanceof ApiRequestError && e.code === 'provider_error'
    } finally {
      if (load.isCurrent()) state.modelLoading.value = false
    }
    if (!load.isCurrent() || load.revision !== flags.selectionRevision) return
    applyNativeDefaultsAfterLoad(state)
  }

  return { loadProviderModels }
}

/** Follow the parent: identity, session, selection and engine props. */
function watchSelectionProps(state: SelectionState, loadProviderModels: () => Promise<void>): void {
  const { ctx, flags } = state
  const { props, draft } = ctx

  watch(identityKey, () => {
    flags.restoreSelectionPending = canRestoreSelection(ctx)
    flags.restoredSelection = undefined
    void loadProviderModels()
  })

  watch(
    () => props.sessionId,
    () => {
      if (!ctx.isScheduledTask.value) draft.prompt.value = draft.load()
      flags.restoreSelectionPending = canRestoreSelection(ctx)
      flags.restoredSelection = undefined
      if (flags.restoreSelectionPending) void loadProviderModels()
    },
  )

  const followProp = (read: () => string | undefined, local: Ref<string>) => {
    watch(read, (next) => {
      if (typeof next === 'string' && next !== local.value) {
        flags.selectionRevision++
        local.value = next
      }
    })
  }
  followProp(() => props.model, state.localModel)
  followProp(() => props.effort, state.localEffort)

  watch(
    () => props.mode,
    (next) => {
      if (next) state.localMode.value = next
    },
  )

  watch(
    () => props.harnessId,
    (next) => {
      if (!next || next === state.localHarnessId.value) return
      // An open chat's engine is known once the chat is loaded: its text goes on there.
      if (props.engineLocked) draft.prompt.value = draft.moveToEngine(next, draft.prompt.value)
      state.localHarnessId.value = next
      if (!props.engineLocked && !ctx.isScheduledTask.value) draft.prompt.value = draft.load()
      if (!props.engineLocked) {
        const defaults = harnessEngineDefaults(next, state.engines.value)
        state.choose(defaults.model, defaults.effort)
        flags.applyEngineDefaultsAfterCatalog = true
      }
      void loadProviderModels()
    },
  )
}

/** Selections the user makes in the composer. */
function createSelectionActions(state: SelectionState, loadProviderModels: () => Promise<void>) {
  const { ctx, flags, harness, localMode, localHarnessId } = state
  const { props, draft, emit } = ctx

  function setMode(mode: HarnessSessionMode): void {
    if (mode === localMode.value) {
      emit.mode(mode)
      return
    }
    localMode.value = mode
    emit.mode(mode)
    if (!ctx.isScheduledTask.value && !harness.composerDirty) {
      applyModeDefaults(state, mode, { resetDirty: true })
    }
  }

  /** A manual engine change: the draft moves along, the engine's defaults apply. */
  function switchEngine(harnessId: HarnessId): void {
    // The visible draft follows a manual engine change.
    if (!ctx.isScheduledTask.value)
      draft.prompt.value = draft.moveToEngine(harnessId, draft.prompt.value)
    localHarnessId.value = harnessId
    emit.harnessId(harnessId)
    const defaults = harnessEngineDefaults(harnessId, state.engines.value)
    state.choose(defaults.model, defaults.effort)
    harness.composerDirty = false
    flags.applyEngineDefaultsAfterCatalog = true
    void loadProviderModels()
  }

  function setHarnessMode(harnessId: HarnessId, mode: HarnessSessionMode): void {
    const harnessChanged = harnessId !== localHarnessId.value
    if (props.engineLocked && harnessChanged) return
    if (harnessId !== 'native' && harnessChanged && state.engineUnavailable(harnessId)) {
      openProviderSettings()
      return
    }
    flags.selectionRevision++
    state.forgetRestore()
    if (harnessChanged) switchEngine(harnessId)
    setMode(mode)
  }

  function toggleMode(): void {
    flags.selectionRevision++
    state.forgetRestore()
    setMode(localMode.value === 'build' ? 'plan' : 'build')
  }

  /** A manual model or effort choice ends pending restores and engine defaults. */
  function chooseManually(apply: () => void): void {
    flags.selectionRevision++
    state.forgetRestore()
    flags.applyEngineDefaultsAfterCatalog = false
    apply()
    if (!flags.applyingDefaults && !ctx.isScheduledTask.value) harness.markComposerDirty()
  }

  /** A catalog model, or the empty "Agent default" where the composer offers it. */
  function setModel(value: string): void {
    const offered = value
      ? state.catalog.value.some((model) => model.id === value)
      : state.offersAgentDefault.value
    if (!offered) return
    chooseManually(() => {
      state.localModel.value = value
      emit.model(value)
    })
  }

  function setEffort(value: string): void {
    chooseManually(() => {
      state.localEffort.value = value
      emit.effort(value)
    })
  }

  /** Take over the parent's selection again (scheduled-task editor reset). */
  function resetSelection(): void {
    flags.selectionRevision++
    flags.applyEngineDefaultsAfterCatalog = false
    localMode.value = props.mode ?? 'build'
    localHarnessId.value = props.harnessId ?? 'native'
    state.localModel.value = props.model ?? ''
    state.localEffort.value = props.effort ?? ''
  }

  return { setHarnessMode, toggleMode, setModel, setEffort, resetSelection }
}

export function useComposerModels(
  props: Readonly<ComposerSelectionProps>,
  isScheduledTask: ComputedRef<boolean>,
  draft: ComposerDraft,
  emitSelection: ComposerSelectionEvents,
) {
  const state = createSelectionState({ props, isScheduledTask, draft, emit: emitSelection })
  const { localHarnessId, catalog, engines } = state
  const { loadProviderModels } = createCatalogLoader(state)
  watchSelectionProps(state, loadProviderModels)
  const onEngineConnectionChanged = (): void => {
    void loadProviderModels()
  }
  let releaseReconnect: (() => void) | undefined

  return {
    localMode: state.localMode,
    localHarnessId,
    localModel: state.localModel,
    localEffort: state.localEffort,
    catalog,
    engines,
    offersAgentDefault: state.offersAgentDefault,
    engineUnavailable: state.engineUnavailable,
    recentEntries: state.recentEntries,
    recentModels: computed(() =>
      localHarnessId.value !== 'claude' ? recentCatalogModels(catalog.value) : [],
    ),
    modelLoading: state.modelLoading,
    modelsUnavailable: state.modelsUnavailable,
    providerMissing: state.providerMissing,
    harnessLabel: computed(() => harnessEngineLabel(localHarnessId.value, engines.value)),
    loadProviderModels,
    ...createSelectionActions(state, loadProviderModels),
    start: (): void => {
      window.addEventListener(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, onEngineConnectionChanged)
      releaseReconnect = onReconnect(() => {
        if (state.loadIncomplete.value) void loadProviderModels()
      })
      void loadProviderModels()
    },
    dispose: (): void => {
      state.flags.modelRequestGeneration++
      releaseReconnect?.()
      window.removeEventListener(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, onEngineConnectionChanged)
    },
  }
}

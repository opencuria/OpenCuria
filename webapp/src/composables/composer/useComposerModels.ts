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
  resolveCatalogModel,
  snapEffort,
  type HarnessEngine,
  type ProviderModel,
} from '@opencuria/chat-core/harnessModels'
import { OPEN_SETTINGS_EVENT } from '@/lib/settingsTabs'
import { loadEngineModelsCached, providerCatalogContext } from '@/services/providerCatalog'
import {
  loadRecentModels,
  recentCatalogModels,
  recentEffortFor,
  useRecentModels,
  type RecentModelEntry,
} from '@/services/recentModels'
import { HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, listHarnessEngines } from '@/services/harness.api'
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
  save(text: string): void
  clear(): void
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

export function useComposerModels(
  props: Readonly<ComposerSelectionProps>,
  isScheduledTask: ComputedRef<boolean>,
  draft: ComposerDraft,
  emitSelection: ComposerSelectionEvents,
) {
  const harness = useHarnessStore()
  const authStore = useAuthStore()
  const prompt = draft.prompt
  const localMode = ref<HarnessSessionMode>(props.mode ?? 'build')
  const localHarnessId = ref<HarnessId>(props.harnessId ?? 'native')
  const localModel = ref(props.model ?? '')
  const localEffort = ref(props.effort ?? '')
  const engineCatalog = ref<ProviderModel[]>([])
  const catalog = computed(() =>
    harnessSessionModels(
      engineCatalog.value,
      localHarnessId.value,
      props.engineLocked
        ? (props.sessionModel ??
            harness.sessions.find((s) => s.id === props.sessionId)?.model ??
            '')
        : undefined,
    ),
  )
  const engines = ref<HarnessEngine[]>([])
  function engineUnavailable(id: HarnessId): boolean {
    return id !== 'native' && !engines.value.find((engine) => engine.id === id)?.connected
  }
  const { entries: recentEntries } = useRecentModels()
  const recentModels = computed(() =>
    localHarnessId.value !== 'claude' ? recentCatalogModels(catalog.value) : [],
  )
  const modelLoading = ref(true)
  const providerMissing = ref(false)
  let applyingDefaults = false
  let applyEngineDefaultsAfterCatalog = false
  let modelRequestGeneration = 0
  let selectionRevision = 0
  let catalogContext = ''
  const canRestoreSelection = () =>
    Boolean(props.restoreLastSelection) &&
    !props.sessionId &&
    !props.engineLocked &&
    !isScheduledTask.value
  let restoreSelectionPending = canRestoreSelection()
  let restoredSelection: RecentModelEntry | undefined

  const harnessLabel = computed(() => harnessEngineLabel(localHarnessId.value, engines.value))

  function applyModeDefaults(mode: HarnessSessionMode, opts: { resetDirty?: boolean } = {}): void {
    const configured = harness.agentDefault(mode)
    // Without an agent default a new chat starts on the first listed model, as
    // on mobile, so a connected provider is enough to send the first prompt.
    const fallback = configured.model || props.sessionId ? undefined : catalog.value[0]
    const defaults = fallback ? { model: fallback.id, effort: configured.effort } : configured
    if (
      isScheduledTask.value ||
      localHarnessId.value !== 'native' ||
      (!defaults.model && !defaults.effort)
    )
      return
    applyingDefaults = true
    try {
      localModel.value = defaults.model
      const catalogModel = resolveCatalogModel(catalog.value, defaults.model)
      localEffort.value = catalogModel ? snapEffort(catalogModel, defaults.effort) : defaults.effort
      emitSelection.model(localModel.value)
      emitSelection.effort(localEffort.value)
    } finally {
      applyingDefaults = false
    }
    if (opts.resetDirty) harness.composerDirty = false
  }

  async function loadProviderModels(): Promise<void> {
    modelLoading.value = true
    providerMissing.value = false
    const requestGeneration = ++modelRequestGeneration
    const currentContext = () =>
      `${authStore.user?.id ?? ''}:${authStore.activeOrganizationId ?? ''}:${providerCatalogContext()}`
    const context = currentContext()
    const engineId = localHarnessId.value
    const nextCatalogContext = `${engineId}:${context}`
    if (catalogContext !== nextCatalogContext) engineCatalog.value = []
    catalogContext = nextCatalogContext
    const revision = selectionRevision
    const promptBeforeLoad = prompt.value
    const isCurrent = () =>
      requestGeneration === modelRequestGeneration &&
      engineId === localHarnessId.value &&
      context === currentContext()
    try {
      const [models] = await Promise.all([
        loadEngineModelsCached(engineId),
        listHarnessEngines()
          .catch(() => [])
          .then((rows) => {
            if (isCurrent()) engines.value = rows
          }),
        engineId !== 'claude' || restoreSelectionPending ? loadRecentModels() : Promise.resolve([]),
      ])
      if (!isCurrent()) return
      engineCatalog.value = models
      if (restoreSelectionPending && revision === selectionRevision) {
        restoreSelectionPending = false
        const recent = recentEntries.value[0]
        if (recent && !engineUnavailable(recent.harnessId)) {
          restoredSelection = recent
          localMode.value = recent.mode
          emitSelection.mode(localMode.value)
          if (recent.harnessId !== engineId) {
            const draftChanged = prompt.value !== promptBeforeLoad
            if (draftChanged) draft.clear()
            localHarnessId.value = recent.harnessId
            localModel.value = ''
            localEffort.value = ''
            emitSelection.harnessId(localHarnessId.value)
            emitSelection.model('')
            emitSelection.effort('')
            if (draftChanged) draft.save(prompt.value)
            else prompt.value = draft.load()
            applyEngineDefaultsAfterCatalog = true
            void loadProviderModels()
            return
          }
        }
      }
      if (restoredSelection && revision === selectionRevision) {
        const rememberedModel = models.find((model) => model.id === restoredSelection?.id)
        if (rememberedModel) {
          localModel.value = rememberedModel.id
          localEffort.value = snapEffort(rememberedModel, restoredSelection.effort)
          emitSelection.model(localModel.value)
          emitSelection.effort(localEffort.value)
          applyEngineDefaultsAfterCatalog = false
          harness.markComposerDirty()
        }
        restoredSelection = undefined
      }
      providerMissing.value = engineUnavailable(engineId) || catalog.value.length === 0
      if (
        engineId !== 'native' &&
        !props.engineLocked &&
        revision === selectionRevision &&
        (applyEngineDefaultsAfterCatalog || !localModel.value)
      ) {
        const defaults = harnessEngineDefaults(engineId, engines.value)
        const remembered = engineId === 'codex' ? recentCatalogModels(models)[0] : undefined
        const model = remembered ?? models.find((item) => item.id === defaults.model) ?? models[0]
        localModel.value = model?.id ?? defaults.model
        const effort =
          (engineId === 'codex' ? recentEffortFor(localModel.value) : '') || defaults.effort
        localEffort.value = model ? snapEffort(model, effort) : effort
        emitSelection.model(localModel.value)
        emitSelection.effort(localEffort.value)
        applyEngineDefaultsAfterCatalog = false
      }
      if (localHarnessId.value === 'native') {
        if (!isScheduledTask.value) await harness.loadAgentConfigs()
      }
    } catch {
      if (!isCurrent()) return
      providerMissing.value = true
      engineCatalog.value = []
    } finally {
      if (isCurrent()) modelLoading.value = false
    }
    if (!isCurrent() || revision !== selectionRevision) return
    if (applyEngineDefaultsAfterCatalog && localHarnessId.value === 'native') {
      applyModeDefaults(localMode.value, { resetDirty: true })
      applyEngineDefaultsAfterCatalog = false
    }
    if (
      localHarnessId.value === 'native' &&
      !isScheduledTask.value &&
      !harness.composerDirty &&
      !props.model &&
      !props.effort
    ) {
      applyModeDefaults(localMode.value, { resetDirty: true })
    }
  }

  watch(
    () => `${authStore.user?.id ?? ''}:${authStore.activeOrganizationId ?? ''}`,
    () => {
      restoreSelectionPending = canRestoreSelection()
      restoredSelection = undefined
      void loadProviderModels()
    },
  )

  watch(
    () => props.sessionId,
    () => {
      if (!isScheduledTask.value) prompt.value = draft.load()
      restoreSelectionPending = canRestoreSelection()
      restoredSelection = undefined
      if (restoreSelectionPending) void loadProviderModels()
    },
  )

  watch(
    () => props.model,
    (next) => {
      if (typeof next === 'string' && next !== localModel.value) {
        selectionRevision++
        localModel.value = next
      }
    },
  )

  watch(
    () => props.effort,
    (next) => {
      if (typeof next === 'string' && next !== localEffort.value) {
        selectionRevision++
        localEffort.value = next
      }
    },
  )

  watch(
    () => props.mode,
    (next) => {
      if (next) localMode.value = next
    },
  )

  watch(
    () => props.harnessId,
    (next) => {
      if (next && next !== localHarnessId.value) {
        localHarnessId.value = next
        if (!isScheduledTask.value) prompt.value = draft.load()
        if (!props.engineLocked) {
          const defaults = harnessEngineDefaults(next, engines.value)
          localModel.value = defaults.model
          localEffort.value = defaults.effort
          emitSelection.model(localModel.value)
          emitSelection.effort(localEffort.value)
          applyEngineDefaultsAfterCatalog = true
        }
        void loadProviderModels()
      }
    },
  )

  function setHarnessMode(harnessId: HarnessId, mode: HarnessSessionMode): void {
    if (props.engineLocked && harnessId !== localHarnessId.value) return
    if (
      harnessId !== 'native' &&
      harnessId !== localHarnessId.value &&
      engineUnavailable(harnessId)
    ) {
      openProviderSettings()
      return
    }
    selectionRevision++
    restoreSelectionPending = false
    restoredSelection = undefined
    const harnessChanged = harnessId !== localHarnessId.value
    // The visible draft follows a manual engine change. Move its cache entry
    // too, otherwise sending only clears the new key and leaves stale text behind.
    if (harnessChanged && !isScheduledTask.value) draft.clear()
    localHarnessId.value = harnessId
    if (harnessChanged) {
      if (!isScheduledTask.value) draft.save(prompt.value)
      emitSelection.harnessId(harnessId)

      const defaults = harnessEngineDefaults(harnessId, engines.value)
      localModel.value = defaults.model
      localEffort.value = defaults.effort
      emitSelection.model(localModel.value)
      emitSelection.effort(localEffort.value)
      harness.composerDirty = false
      applyEngineDefaultsAfterCatalog = true
      void loadProviderModels()
    }
    setMode(mode)
  }

  function setMode(mode: HarnessSessionMode): void {
    if (mode === localMode.value) {
      emitSelection.mode(mode)
      return
    }
    localMode.value = mode
    emitSelection.mode(mode)
    if (!isScheduledTask.value && !harness.composerDirty)
      applyModeDefaults(mode, { resetDirty: true })
  }

  function toggleMode(): void {
    selectionRevision++
    restoreSelectionPending = false
    restoredSelection = undefined
    setMode(localMode.value === 'build' ? 'plan' : 'build')
  }

  function setModel(value: string): void {
    if (!catalog.value.some((model) => model.id === value)) return
    selectionRevision++
    restoreSelectionPending = false
    restoredSelection = undefined
    applyEngineDefaultsAfterCatalog = false
    localModel.value = value
    emitSelection.model(value)
    if (!applyingDefaults && !isScheduledTask.value) harness.markComposerDirty()
  }

  function setEffort(value: string): void {
    selectionRevision++
    restoreSelectionPending = false
    restoredSelection = undefined
    applyEngineDefaultsAfterCatalog = false
    localEffort.value = value
    emitSelection.effort(value)
    if (!applyingDefaults && !isScheduledTask.value) harness.markComposerDirty()
  }

  /** Take over the parent's selection again (scheduled-task editor reset). */
  function resetSelection(): void {
    selectionRevision++
    applyEngineDefaultsAfterCatalog = false
    localMode.value = props.mode ?? 'build'
    localHarnessId.value = props.harnessId ?? 'native'
    localModel.value = props.model ?? ''
    localEffort.value = props.effort ?? ''
  }

  function start(): void {
    window.addEventListener(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, loadProviderModels)
    void loadProviderModels()
  }

  function dispose(): void {
    modelRequestGeneration++
    window.removeEventListener(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, loadProviderModels)
  }

  return {
    localMode,
    localHarnessId,
    localModel,
    localEffort,
    catalog,
    engines,
    engineUnavailable,
    recentEntries,
    recentModels,
    modelLoading,
    providerMissing,
    harnessLabel,
    loadProviderModels,
    setHarnessMode,
    toggleMode,
    setModel,
    setEffort,
    resetSelection,
    start,
    dispose,
  }
}

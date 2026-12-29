import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { computed, reactive, ref } from 'vue'
import { ApiRequestError } from '@opencuria/client/api'
import type { HarnessEngine } from '@opencuria/chat-core/harnessModels'
import { buildProviderModel } from '@opencuria/chat-core/harnessModels.fixtures'

import { OPEN_SETTINGS_EVENT } from '@/lib/settingsTabs'
import { HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, listHarnessEngines } from '@/services/harness.api'
import { loadEngineModelsCached } from '@/services/providerCatalog'
import { useComposerModels, type ComposerSelectionProps } from './useComposerModels'

const reconnects = new Set<() => void>()
vi.mock('@/services/socket', () => ({
  onReconnect: (callback: () => void) => {
    reconnects.add(callback)
    return () => reconnects.delete(callback)
  },
}))
function reconnect(): void {
  for (const callback of reconnects) callback()
}

const recent = vi.hoisted(() => ({
  entries: { value: [] as { id: string; effort: string; harnessId: string; mode: string }[] },
}))
vi.mock('@/services/providerCatalog', () => ({
  loadEngineModelsCached: vi.fn(),
  providerCatalogContext: () => 'ctx',
}))
vi.mock('@/services/recentModels', async () => {
  const { ref: vueRef } = await import('vue')
  const entries = vueRef(recent.entries.value)
  recent.entries = entries
  return {
    loadRecentModels: vi.fn(() => Promise.resolve(entries.value)),
    useRecentModels: () => ({ entries }),
    recentCatalogModels: (models: { id: string }[]) =>
      models.filter((model) => entries.value.some((entry) => entry.id === model.id)),
    recentEffortFor: (id: string) => entries.value.find((entry) => entry.id === id)?.effort ?? '',
  }
})
vi.mock('@/services/harness.api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/services/harness.api')>()),
  listHarnessEngines: vi.fn(),
}))

const harness = reactive({
  sessions: [] as { id: string; model: string }[],
  composerDirty: false,
  agentDefault: vi.fn<(mode: string) => { model: string; effort: string }>(() => ({
    model: '',
    effort: '',
  })),
  markComposerDirty: vi.fn(() => {
    harness.composerDirty = true
  }),
  loadAgentConfigs: vi.fn(() => Promise.resolve()),
})
vi.mock('@/stores/harness', () => ({ useHarnessStore: () => harness }))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ user: { id: 1 }, activeOrganizationId: 'org' }),
}))

const NATIVE = [
  buildProviderModel({
    id: 'acme/think',
    reasoning_efforts: ['low', 'high'],
    default_effort: 'low',
  }),
  buildProviderModel({ id: 'acme/fast' }),
]
const CODEX = [
  buildProviderModel({ id: 'openai/gpt', provider: 'openai', reasoning_efforts: ['medium'] }),
]

const AWAY = new ApiRequestError(502, 'The server answered with error 502.')

function engine(id: HarnessEngine['id'], connected: boolean): HarnessEngine {
  return {
    id,
    name: id,
    modes: ['build', 'plan'],
    connected,
    default_model: null,
    default_effort: null,
  }
}

const started: { dispose: () => void }[] = []

function setup(props: Partial<ComposerSelectionProps> = {}, scheduled = false) {
  const prompt = ref('draft')
  const draft = {
    prompt,
    load: vi.fn(() => 'cached'),
    moveToEngine: vi.fn((engineId: string, text: string) => `${engineId}: ${text}`),
  }
  const emitted = { model: vi.fn(), effort: vi.fn(), mode: vi.fn(), harnessId: vi.fn() }
  const reactiveProps = reactive<ComposerSelectionProps>({ workspaceId: 'ws-1', ...props })
  const models = useComposerModels(
    reactiveProps,
    computed(() => scheduled),
    draft,
    emitted,
  )
  started.push(models)
  return { models, draft, emitted, props: reactiveProps }
}

beforeEach(() => {
  vi.clearAllMocks()
  harness.composerDirty = false
  harness.agentDefault.mockReturnValue({ model: '', effort: '' })
  recent.entries.value = []
  vi.mocked(loadEngineModelsCached).mockImplementation((engineId) =>
    Promise.resolve(engineId === 'codex' ? CODEX : NATIVE),
  )
  vi.mocked(listHarnessEngines).mockResolvedValue([engine('codex', true), engine('claude', false)])
})

afterEach(() => {
  for (const models of started.splice(0)) models.dispose()
})

describe('useComposerModels', () => {
  it('loads the native catalog and applies the mode agent default with a supported effort', async () => {
    harness.agentDefault.mockReturnValue({ model: 'acme/think', effort: 'max' })
    const { models, emitted } = setup()
    models.start()
    expect(models.modelLoading.value).toBe(true)
    await flushPromises()
    expect(models.modelLoading.value).toBe(false)
    expect(models.catalog.value).toEqual(NATIVE)
    expect([models.localModel.value, models.localEffort.value]).toEqual(['acme/think', 'low'])
    expect(emitted.model).toHaveBeenLastCalledWith('acme/think')
    expect(models.providerMissing.value).toBe(false)
  })

  it('starts a new chat on the first model without an agent default, but not a scheduled task', async () => {
    const chat = setup()
    chat.models.start()
    await flushPromises()
    expect(chat.models.localModel.value).toBe('acme/think')
    const task = setup({}, true)
    task.models.start()
    await flushPromises()
    expect(task.models.localModel.value).toBe('')
  })

  it('accepts only catalog models and marks a manual choice', async () => {
    const { models, emitted } = setup()
    models.start()
    await flushPromises()
    models.setModel('unknown/model')
    expect(emitted.model).not.toHaveBeenCalledWith('unknown/model')
    models.setModel('acme/fast')
    models.setEffort('high')
    expect([models.localModel.value, models.localEffort.value]).toEqual(['acme/fast', 'high'])
    expect(harness.markComposerDirty).toHaveBeenCalled()
  })

  it('switches mode with its defaults unless the user chose already', async () => {
    harness.agentDefault.mockImplementation((mode) =>
      mode === 'plan' ? { model: 'acme/fast', effort: '' } : { model: 'acme/think', effort: 'low' },
    )
    const { models, emitted } = setup()
    models.start()
    await flushPromises()
    models.toggleMode()
    expect(emitted.mode).toHaveBeenLastCalledWith('plan')
    expect(models.localModel.value).toBe('acme/fast')
    models.setModel('acme/think')
    models.toggleMode()
    models.toggleMode()
    expect(models.localMode.value).toBe('plan')
    expect(models.localModel.value).toBe('acme/think')
  })

  it('sends a disconnected engine to provider settings and switches to a connected one', async () => {
    const opened = vi.fn()
    window.addEventListener(OPEN_SETTINGS_EVENT, opened)
    const { models, emitted, draft } = setup()
    models.start()
    await flushPromises()
    models.setHarnessMode('claude', 'build')
    expect(opened).toHaveBeenCalledOnce()
    expect(models.localHarnessId.value).toBe('native')
    models.setHarnessMode('codex', 'plan')
    await flushPromises()
    expect(draft.prompt.value).toBe('codex: draft')
    expect(emitted.harnessId).toHaveBeenCalledWith('codex')
    expect(loadEngineModelsCached).toHaveBeenLastCalledWith('codex')
    expect([models.localModel.value, models.localEffort.value]).toEqual(['openai/gpt', 'medium'])
    expect(models.localMode.value).toBe('plan')
    window.removeEventListener(OPEN_SETTINGS_EVENT, opened)
  })

  it('reports a missing provider when no model is offered', async () => {
    vi.mocked(loadEngineModelsCached).mockResolvedValueOnce([])
    const { models } = setup()
    models.start()
    await flushPromises()
    expect(models.providerMissing.value).toBe(true)
    expect(models.modelsUnavailable.value).toBe(false)
  })

  it('loads models the server did not answer with again once it is back', async () => {
    vi.mocked(loadEngineModelsCached).mockRejectedValueOnce(AWAY)
    vi.mocked(listHarnessEngines).mockRejectedValueOnce(AWAY)
    const { models } = setup()
    models.start()
    await flushPromises()
    expect(models.providerMissing.value).toBe(false)
    expect(models.modelsUnavailable.value).toBe(true)
    expect(models.localModel.value).toBe('')

    reconnect()
    await flushPromises()
    expect(models.modelsUnavailable.value).toBe(false)
    expect(models.localModel.value).toBe('acme/think')

    // Nothing is missing any more: the next reconnect loads nothing.
    reconnect()
    expect(loadEngineModelsCached).toHaveBeenCalledTimes(2)
  })

  it('keeps the known models and engines when a later load fails', async () => {
    const { models } = setup()
    models.start()
    await flushPromises()
    models.setHarnessMode('codex', 'build')
    await flushPromises()
    vi.mocked(listHarnessEngines).mockRejectedValueOnce(AWAY)
    await models.loadProviderModels()
    expect(models.providerMissing.value).toBe(false)
    vi.mocked(loadEngineModelsCached).mockRejectedValueOnce(AWAY)
    await models.loadProviderModels()
    expect(models.catalog.value).toEqual(CODEX)
    expect(models.engineUnavailable('codex')).toBe(false)
    expect(models.modelsUnavailable.value).toBe(false)
  })

  it("takes an open chat's text along once its engine is known", async () => {
    const { models, props, draft } = setup({ sessionId: 's1', engineLocked: true })
    models.start()
    await flushPromises()
    props.harnessId = 'codex'
    await flushPromises()
    expect(draft.moveToEngine).toHaveBeenCalledWith('codex', 'draft')
    expect(draft.prompt.value).toBe('codex: draft')
  })

  it('restores the last engine and model of a new chat', async () => {
    recent.entries.value = [
      { id: 'openai/gpt', effort: 'medium', harnessId: 'codex', mode: 'plan' },
    ]
    const { models, emitted } = setup({ restoreLastSelection: true })
    models.start()
    await flushPromises()
    expect(emitted.mode).toHaveBeenCalledWith('plan')
    expect(emitted.harnessId).toHaveBeenCalledWith('codex')
    expect(models.localHarnessId.value).toBe('codex')
    expect(models.localModel.value).toBe('openai/gpt')
    expect(models.recentModels.value.map((model) => model.id)).toEqual(['openai/gpt'])
  })

  it('starts a new chat with the agent default when there is no last model or it is gone', async () => {
    harness.agentDefault.mockReturnValue({ model: 'acme/fast', effort: '' })
    const first = setup({ restoreLastSelection: true })
    first.models.start()
    await flushPromises()
    expect(first.emitted.mode).not.toHaveBeenCalled()
    expect(first.models.localModel.value).toBe('acme/fast')

    recent.entries.value = [{ id: 'acme/gone', effort: 'high', harnessId: 'native', mode: 'plan' }]
    const next = setup({ restoreLastSelection: true })
    next.models.start()
    await flushPromises()
    expect(next.emitted.mode).toHaveBeenCalledWith('plan')
    expect(next.models.localModel.value).toBe('acme/fast')
  })

  it('reloads when an engine connects and stops listening on dispose', async () => {
    const { models } = setup()
    models.start()
    await flushPromises()
    window.dispatchEvent(new Event(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT))
    expect(loadEngineModelsCached).toHaveBeenCalledTimes(2)
    models.dispose()
    window.dispatchEvent(new Event(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT))
    expect(loadEngineModelsCached).toHaveBeenCalledTimes(2)
    expect(reconnects.size).toBe(0)
  })

  it('takes the parent selection back on reset', async () => {
    const { models, props } = setup({ model: 'acme/fast', effort: '', mode: 'plan' }, true)
    models.start()
    await flushPromises()
    models.setModel('acme/think')
    props.model = 'acme/fast'
    models.resetSelection()
    expect([models.localModel.value, models.localMode.value]).toEqual(['acme/fast', 'plan'])
  })
})

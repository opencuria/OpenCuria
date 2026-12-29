import { beforeEach, describe, expect, it, vi } from 'vitest'
import { STORED, writeStored, removeStored } from '@/lib/browserStorage'
import { flushPromises } from '@vue/test-utils'
import * as harnessApi from '@/services/harness.api'
import type { components } from '@opencuria/chat-core/generated/openapi'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'
import { ApiRequestError } from '@opencuria/client/api'
import { useAuthStore } from '@/stores/auth'
import {
  codexModels,
  codexModelsMock,
  composerTask,
  editorText,
  enableCodex,
  listHarnessEnginesMock,
  mountInput,
  nativeModelsMock,
  setEditorText,
  setupComposer,
  sentDrafts,
} from './HarnessChatInput.fixtures'
import { nth } from '@/components/queries.fixtures'

type RecentModelRow = components['schemas']['RecentModelOut']

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

vi.mock('vue-sonner', async () => (await import('./composerModules.fixtures')).sonnerModule)

vi.mock('@/services/harness.api', async () =>
  (await import('./composerModules.fixtures')).harnessApiModule(),
)

describe('HarnessChatInput model selection', () => {
  beforeEach(setupComposer)

  it.each([
    {
      harnessId: 'native',
      mode: 'plan',
      model: 'openrouter/model-big',
      effort: 'low',
      label: 'OpenCuria Plan',
    },
    {
      harnessId: 'claude',
      mode: 'build',
      model: 'sonnet',
      effort: 'high',
      label: 'Claude Agent Build',
    },
    {
      harnessId: 'codex',
      mode: 'build',
      model: 'chatgpt/gpt-6.1-sol',
      effort: 'ultra',
      label: 'Codex Build',
    },
    {
      harnessId: 'codex',
      mode: 'plan',
      model: 'openrouter/vendor/codex',
      effort: 'low',
      label: 'Codex Plan',
    },
  ] as const)(
    'restores the last $harnessId $mode selection for a new chat',
    async ({ harnessId, mode, model, effort, label }) => {
      enableCodex()
      vi.mocked(harnessApi.listRecentModels).mockResolvedValue([
        { model, effort, harness_id: harnessId, mode, last_used_at: '' },
      ])
      const wrapper = mountInput({ restoreLastSelection: true })
      await flushPromises()
      expect(wrapper.get('[data-testid="composer-mode-trigger"]').text()).toContain(label)
      await setEditorText(wrapper, 'New chat')
      await wrapper.get('[data-testid="composer-send"]').trigger('click')
      expect(sentDrafts(wrapper)[0]).toEqual({
        prompt: 'New chat',
        mode,
        model,
        skillIds: [],
        effort,
        harnessId,
      })
      wrapper.unmount()
    },
  )

  it.each([{ sessionId: 'existing', engineLocked: true }, { task: composerTask() }])(
    'preserves an existing session or task selection: %j',
    async (props) => {
      enableCodex()
      vi.mocked(harnessApi.listRecentModels).mockResolvedValue([
        {
          model: 'chatgpt/gpt-6.1-sol',
          effort: 'ultra',
          harness_id: 'codex',
          mode: 'plan',
          last_used_at: '',
        },
      ])
      const wrapper = mountInput({ ...props, restoreLastSelection: true })
      await flushPromises()
      expect(wrapper.get('[data-testid="composer-mode-trigger"]').text()).toContain(
        'OpenCuria Build',
      )
      expect(wrapper.emitted('update:harnessId')).toBeUndefined()
      wrapper.unmount()
    },
  )

  it('keeps text entered while the saved agent selection is loading', async () => {
    enableCodex()
    let resolveRecents!: (rows: RecentModelRow[]) => void
    vi.mocked(harnessApi.listRecentModels).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveRecents = resolve
        }),
    )
    const wrapper = mountInput({ restoreLastSelection: true })
    await flushPromises()
    await setEditorText(wrapper, 'Keep this draft')
    resolveRecents([
      {
        model: 'chatgpt/gpt-6.1-sol',
        effort: 'ultra',
        harness_id: 'codex',
        mode: 'build',
        last_used_at: '',
      },
    ])
    await flushPromises()
    expect(editorText(wrapper)).toBe('Keep this draft')
    expect(wrapper.get('[data-testid="composer-mode-trigger"]').text()).toContain('Codex Build')
    await wrapper.get('[data-testid="composer-send"]').trigger('click')
    expect(sentDrafts(wrapper)[0]).toEqual({
      prompt: 'Keep this draft',
      mode: 'build',
      model: 'chatgpt/gpt-6.1-sol',
      skillIds: [],
      effort: 'ultra',
      harnessId: 'codex',
    })
    wrapper.unmount()
  })

  it('creates a Codex chat with backend defaults through the existing mode/model menus', async () => {
    enableCodex('openrouter/vendor/codex')
    const wrapper = mountInput()
    await flushPromises()
    await wrapper.get('[data-testid="composer-mode-codex-plan"]').trigger('click')
    await flushPromises()
    expect(harnessApi.listEngineModels).toHaveBeenCalledWith('codex')
    expect(wrapper.get('[data-testid="composer-mode-trigger"]').text()).toContain('Codex Plan')
    expect(wrapper.get('[data-testid="composer-model-trigger"]').text()).toContain('Router Codex')
    expect(wrapper.find('[data-testid="composer-model-openrouter/vendor/codex"]').exists()).toBe(
      true,
    )
    await setEditorText(wrapper, 'Use Codex')
    await wrapper.get('[data-testid="composer-send"]').trigger('click')
    expect(sentDrafts(wrapper).slice(-1)[0]).toEqual({
      prompt: 'Use Codex',
      mode: 'plan',
      model: 'openrouter/vendor/codex',
      skillIds: [],
      effort: 'high',
      harnessId: 'codex',
    })
    wrapper.unmount()
  })

  it('locks an existing Codex chat to its persisted provider, not the editable draft model', async () => {
    enableCodex()
    const wrapper = mountInput({
      harnessId: 'codex',
      engineLocked: true,
      sessionModel: 'openrouter/vendor/original',
      model: 'openrouter/vendor/codex',
      effort: 'high',
    })
    await flushPromises()
    expect(
      wrapper.get('[data-testid="composer-mode-native-build"]').attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="composer-mode-claude-build"]').attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="composer-mode-codex-plan"]').attributes('disabled'),
    ).toBeUndefined()
    expect(wrapper.find('[data-testid="composer-model-chatgpt/gpt-6.1-sol"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="composer-model-openrouter/vendor/codex"]').exists()).toBe(
      true,
    )
    await wrapper.setProps({
      selection: { harnessId: 'codex', model: 'chatgpt/gpt-6.1-sol', effort: 'high' },
    })
    expect(wrapper.find('[data-testid="composer-model-chatgpt/gpt-6.1-sol"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('shows and keeps the agent default for a chat stored without a model', async () => {
    // A scheduled run's chat: the session has no model, its runs use the agent default.
    const wrapper = mountInput({ sessionId: 'scheduled-run', sessionModel: '', engineLocked: true })
    await flushPromises()
    const trigger = () => wrapper.get('[data-testid="composer-model-trigger"]').text()
    expect(trigger()).toContain('Agent default')
    // Neither the load nor a mode change pins the agent default into the chat.
    await wrapper.get('[data-testid="composer-mode-native-plan"]').trigger('click')
    await flushPromises()
    expect(trigger()).toContain('Agent default')
    expect(wrapper.emitted('update:model')).toBeUndefined()
    const send = async (prompt: string) => {
      await setEditorText(wrapper, prompt)
      await wrapper.get('[data-testid="composer-send"]').trigger('click')
      return sentDrafts(wrapper).slice(-1)[0]
    }
    expect(await send('Follow up')).toMatchObject({ mode: 'plan', model: '', effort: '' })

    await wrapper.get('[data-testid="composer-model-openrouter/model-small"]').trigger('click')
    expect(trigger()).toContain('Small')
    expect(await send('On Small')).toMatchObject({ model: 'openrouter/model-small' })
    await wrapper.get('[data-testid="composer-model-default"]').trigger('click')
    expect(wrapper.emitted('update:model')?.slice(-1)[0]).toEqual([''])
    expect(trigger()).toContain('Agent default')
    expect(await send('Back to the default')).toMatchObject({ model: '', effort: '' })
    wrapper.unmount()
  })

  it.each([
    { chat: 'a chat with its own model', sessionId: 'own', sessionModel: 'openrouter/model-small' },
    { chat: 'a chat not loaded yet', sessionId: 'loading', sessionModel: undefined },
    { chat: 'a new chat', sessionId: undefined, sessionModel: undefined },
  ])('offers no agent default to $chat', async ({ sessionId, sessionModel }) => {
    const wrapper = mountInput({ sessionId, sessionModel, model: sessionModel })
    await flushPromises()
    expect(wrapper.find('[data-testid="composer-model-default"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="composer-model-trigger"]').text()).not.toContain(
      'Agent default',
    )
    wrapper.unmount()
  })

  it('returns a scheduled task to the agent default after a model was chosen', async () => {
    const wrapper = mountInput({
      task: composerTask(),
      model: 'openrouter/model-big',
      effort: 'high',
    })
    await flushPromises()
    expect(wrapper.get('[data-testid="composer-model-trigger"]').text()).toContain('Big')
    await wrapper.get('[data-testid="composer-model-default"]').trigger('click')
    expect(wrapper.emitted('update:model')).toEqual([['']])
    expect(wrapper.emitted('update:effort')).toEqual([['']])
    expect(wrapper.get('[data-testid="composer-model-trigger"]').text()).toContain('Agent default')
    wrapper.unmount()
  })

  it('falls back to a supported effort if a remembered Codex effort is unavailable', async () => {
    enableCodex()
    vi.mocked(harnessApi.listRecentModels).mockResolvedValue([
      {
        model: 'openrouter/vendor/codex',
        effort: 'ultra',
        harness_id: 'native',
        mode: 'build',
        last_used_at: '',
      },
    ])
    const wrapper = mountInput({ harnessId: 'codex' })
    await flushPromises()
    expect(wrapper.emitted('update:effort')?.slice(-1)[0]).toEqual(['high'])
    wrapper.unmount()
  })

  it('does not replace a new selection when a stale catalog response finishes', async () => {
    enableCodex()
    let resolve!: (models: ProviderModel[]) => void
    vi.mocked(harnessApi.listEngineModels).mockImplementationOnce(
      () =>
        new Promise((done) => {
          resolve = done
        }),
    )
    const wrapper = mountInput({ harnessId: 'codex' })
    await flushPromises()
    await wrapper.setProps({
      selection: { harnessId: 'codex', model: 'openrouter/vendor/codex', effort: 'high' },
    })
    resolve(codexModels)
    await flushPromises()
    expect(wrapper.emitted('update:model')).toBeUndefined()
    expect(wrapper.emitted('update:effort')).toBeUndefined()
    expect(wrapper.get('[data-testid="composer-model-trigger"]').text()).toContain('Router Codex')
    wrapper.unmount()
  })

  it('ignores an external catalog response belonging to a previous user', async () => {
    enableCodex()
    let resolveFirst!: (models: ProviderModel[]) => void
    vi.mocked(harnessApi.listEngineModels)
      .mockImplementationOnce(
        () =>
          new Promise((done) => {
            resolveFirst = done
          }),
      )
      .mockResolvedValueOnce([nth(codexModels, 1)])
    const wrapper = mountInput({ harnessId: 'codex', model: 'openrouter/vendor/codex' })
    await flushPromises()
    const auth = useAuthStore()
    auth.user = { ...auth.user, id: 999 } as NonNullable<typeof auth.user>
    writeStored(STORED.user, JSON.stringify({ id: 999 }))
    await flushPromises()
    resolveFirst([nth(codexModels, 0)])
    await flushPromises()
    expect(wrapper.find('[data-testid="composer-model-openrouter/vendor/codex"]').exists()).toBe(
      true,
    )
    expect(wrapper.find('[data-testid="composer-model-chatgpt/gpt-6.1-sol"]').exists()).toBe(false)
    wrapper.unmount()
    removeStored(STORED.user)
  })

  it('reports external auth/catalog failure explicitly instead of using native models', async () => {
    enableCodex()
    codexModelsMock.mockRejectedValue(
      new ApiRequestError(502, 'Engine model catalog is temporarily unavailable', 'provider_error'),
    )
    const wrapper = mountInput({ harnessId: 'codex', model: 'chatgpt/gpt-6.1-sol' })
    await flushPromises()
    expect(wrapper.get('[data-testid="composer-provider-cta"]').text()).toContain(
      'Codex unavailable',
    )
    expect(nativeModelsMock).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="composer-model-openrouter/model-big"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('offers the four combined harness/mode choices and uses the Claude catalog separately', async () => {
    const wrapper = mountInput()
    await vi.waitFor(() => {
      expect(listHarnessEnginesMock).toHaveBeenCalled()
    })
    await flushPromises()
    expect(wrapper.find('[data-testid="composer-mode-native-build"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-mode-native-plan"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-mode-claude-build"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-mode-claude-plan"]').exists()).toBe(true)

    expect(wrapper.find('[data-testid="composer-mode-codex-build"]').exists()).toBe(false)

    await wrapper.find('[data-testid="composer-mode-claude-build"]').trigger('click')
    await vi.waitFor(() => {
      expect(wrapper.get('[data-testid="composer-model-trigger"]').text()).toContain(
        'Claude Sonnet',
      )
    })
    expect(wrapper.emitted('update:harnessId')?.slice(-1)[0]).toEqual(['claude'])
    expect(wrapper.find('[data-testid="composer-mode-trigger"]').text()).toContain(
      'Claude Agent Build',
    )

    await setEditorText(wrapper, 'Use Claude')
    await wrapper.find('[data-testid="composer-send"]').trigger('click')
    expect(sentDrafts(wrapper).slice(-1)[0]).toEqual({
      prompt: 'Use Claude',
      mode: 'build',
      model: 'sonnet',
      skillIds: [],
      effort: 'high',
      harnessId: 'claude',
    })
  })

  it.each([[], null])(
    'does not invent engine choices when discovery returns %s',
    async (engines) => {
      if (engines) listHarnessEnginesMock.mockResolvedValue(engines)
      else listHarnessEnginesMock.mockRejectedValue(new Error('Unavailable'))
      const wrapper = mountInput()
      await flushPromises()
      expect(wrapper.findAll('[data-testid^="composer-mode-native-"]')).toHaveLength(0)
      expect(wrapper.findAll('[data-testid^="composer-mode-claude-"]')).toHaveLength(0)
      expect(wrapper.findAll('[data-testid^="composer-mode-codex-"]')).toHaveLength(0)
      wrapper.unmount()
    },
  )
})

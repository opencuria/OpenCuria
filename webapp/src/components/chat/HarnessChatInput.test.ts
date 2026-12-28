import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import VoiceInputControl from './VoiceInputControl.vue'
import type { VueWrapper } from '@vue/test-utils'
import { OPEN_SETTINGS_EVENT } from '@/lib/settingsTabs'
import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import {
  composerTask,
  editorCursor,
  editorText,
  enableCodex,
  listAgentConfigsMock,
  mountInput,
  nativeModelsMock,
  setEditorText,
  setupComposer,
  sentDrafts,
} from './HarnessChatInput.fixtures'
import { STORED_FAMILIES, readStored, storedFamilyKey, writeStored } from '@/lib/browserStorage'
import { nth } from '@/components/queries.fixtures'
import { buildProviderModel } from '@opencuria/chat-core/harnessModels.fixtures'
import { ConnectionError } from '@opencuria/client/connection'

/** Composer draft of `scope` (`<workspace>-<chat>-<engine>`) in browser storage. */
const chatDraft = (scope: string) => storedFamilyKey(STORED_FAMILIES.chatInput, scope)

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

vi.mock('vue-sonner', async () => (await import('./composerModules.fixtures')).sonnerModule)

vi.mock('@/services/harness.api', async () =>
  (await import('./composerModules.fixtures')).harnessApiModule(),
)

describe('HarnessChatInput', () => {
  beforeEach(setupComposer)

  afterEach(() => {
    document.body
      .querySelectorAll('[data-testid="composer-suggestions-portal"]')
      .forEach((node) => {
        node.remove()
      })
  })

  it('appends cleaned dictation to an existing draft for review before sending', async () => {
    const wrapper = mountInput({ sessionId: 'voice-append' })
    await flushPromises()
    await setEditorText(wrapper, 'Existing instruction.')
    wrapper.findComponent(VoiceInputControl).vm.$emit('result', 'Please adjust this button.')
    await flushPromises()
    expect(editorText(wrapper)).toBe('Existing instruction.\nPlease adjust this button.')
    expect(wrapper.emitted('send')).toBeUndefined()
    await wrapper.get('[data-testid="composer-send"]').trigger('click')
    expect(sentDrafts(wrapper)[0]?.prompt).toBe('Existing instruction.\nPlease adjust this button.')
    wrapper.unmount()
  })

  it('replaces the toolbar while dictating and blocks keyboard sending until it settles', async () => {
    const wrapper = mountInput({ sessionId: 'voice-busy' }, document.body)
    await flushPromises()
    await setEditorText(wrapper, 'Wait for dictation.')
    const control = wrapper.findComponent(VoiceInputControl)
    control.vm.$emit('busy', true)
    await flushPromises()
    for (const id of ['composer-send', 'composer-context-usage'])
      expect(wrapper.find(`[data-testid="${id}"]`).exists(), id).toBe(false)
    expect(wrapper.get('[data-testid="composer-attach"]').isVisible()).toBe(false)
    expect(wrapper.get('[data-testid="composer-toolbar-leading"]').isVisible()).toBe(false)
    expect(control.isVisible()).toBe(true)
    await wrapper.get('[data-testid="composer-textarea"]').trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('send')).toBeUndefined()
    control.vm.$emit('busy', false)
    await flushPromises()
    expect(wrapper.get('[data-testid="composer-toolbar-leading"]').isVisible()).toBe(true)
    expect(wrapper.get('[data-testid="composer-send"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="composer-send"]').trigger('click')
    expect(sentDrafts(wrapper)[0]?.prompt).toBe('Wait for dictation.')
    wrapper.unmount()
  })

  it('sends dictation directly when voice input asks for it', async () => {
    const wrapper = mountInput({ sessionId: 'voice-send' })
    await flushPromises()
    await setEditorText(wrapper, 'Context.')
    const control = wrapper.findComponent(VoiceInputControl)
    control.vm.$emit('busy', true)
    await flushPromises()
    // The result arrives while voice is still busy; the flag clears in the same flush.
    control.vm.$emit('result', 'Do it now.', undefined, true)
    control.vm.$emit('busy', false)
    await flushPromises()
    expect(sentDrafts(wrapper)[0]?.prompt).toBe('Context.\nDo it now.')
    expect(editorText(wrapper)).toBe('')
    wrapper.unmount()
  })

  it('renders inline badges and removes only the selected mention via its icon X', async () => {
    const wrapper = mountInput()
    await flushPromises()
    await setEditorText(wrapper, 'Review @file:/workspace/src/shell.py with @agent:plan please')
    expect(wrapper.get('[data-testid="composer-file-badge"]').text()).toContain('shell.py')
    expect(wrapper.get('[data-testid="composer-file-badge"]').attributes('title')).toBe(
      '/workspace/src/shell.py',
    )
    expect(wrapper.get('[data-testid="composer-agent-badge"]').text()).toContain('plan')
    expect(editorText(wrapper)).toBe('Review @file:/workspace/src/shell.py with @agent:plan please')
    await wrapper
      .get('[data-testid="composer-file-badge"] [data-testid="composer-badge-remove"]')
      .trigger('click')
    expect(editorText(wrapper)).toBe('Review with @agent:plan please')
    expect(wrapper.find('[data-testid="composer-file-badge"]').exists()).toBe(false)
    await wrapper.get('[data-testid="composer-textarea"]').trigger('keydown', { key: 'Enter' })
    expect(sentDrafts(wrapper)[0]?.prompt).toBe('Review with @agent:plan please')
  })

  it('leaves unsafe or incomplete tokens as editable plain text', async () => {
    const wrapper = mountInput()
    await setEditorText(wrapper, 'See @file:/workspace/../secret.png and @file:')
    expect(wrapper.find('[data-testid="composer-file-badge"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="mention-images"]').exists()).toBe(false)
  })

  it('shows settings CTA when the model catalog has no available models', async () => {
    nativeModelsMock.mockResolvedValue([])
    const wrapper = mountInput()
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="composer-provider-cta"]').exists()).toBe(true)
    })
    const events: unknown[] = []
    const listener = (e: Event) => {
      const detail: unknown = e instanceof CustomEvent ? e.detail : undefined
      events.push(detail ?? {})
    }
    window.addEventListener(OPEN_SETTINGS_EVENT, listener)
    try {
      await wrapper.get('[data-testid="composer-provider-cta"]').trigger('click')
      expect(events).toEqual([{ tab: 'provider' }])
    } finally {
      window.removeEventListener(OPEN_SETTINGS_EVENT, listener)
    }
  })

  it('keeps Send disabled for a new chat while no model is available', async () => {
    nativeModelsMock.mockResolvedValue([])
    listAgentConfigsMock.mockResolvedValue([])
    const wrapper = mountInput()
    await flushPromises()
    await setEditorText(wrapper, 'hello')
    const send = wrapper.get('[data-testid="composer-send"]')
    expect(send.attributes('disabled')).toBeDefined()
    expect(send.attributes('title')).toBe('Choose a model first')
    await wrapper.get('[data-testid="composer-textarea"]').trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('send')).toBeUndefined()
    expect(editorText(wrapper)).toBe('hello')
  })

  it('starts a new chat on the first listed model without an agent default', async () => {
    listAgentConfigsMock.mockResolvedValue([])
    const wrapper = mountInput()
    await flushPromises()
    const models = wrapper.emitted('update:model') ?? []
    expect(models[models.length - 1]).toEqual(['openrouter/model-big'])
    await setEditorText(wrapper, 'hello')
    await wrapper.get('[data-testid="composer-send"]').trigger('click')
    expect(sentDrafts(wrapper)[0]?.model).toBe('openrouter/model-big')
  })

  it('keeps the session model of an existing chat instead of the first listed one', async () => {
    listAgentConfigsMock.mockResolvedValue([])
    const wrapper = mountInput({ sessionId: 'session-1', model: '' })
    await flushPromises()
    expect(wrapper.emitted('update:model') ?? []).not.toContainEqual(['openrouter/model-big'])
  })

  it('toggles plan/build with Shift+Tab', async () => {
    const wrapper = mountInput({ mode: 'build' })
    await wrapper.trigger('keydown', { key: 'Tab', shiftKey: true })
    expect(wrapper.emitted('update:mode')?.[0]).toEqual(['plan'])
    await wrapper.trigger('keydown', { key: 'Tab', shiftKey: true })
    expect(wrapper.emitted('update:mode')?.[1]).toEqual(['build'])
  })

  it('sends prompt, mode, model, skill ids, and effort', async () => {
    const wrapper = mountInput({ mode: 'plan' })
    await flushPromises()
    const textarea = wrapper.get('[data-testid="composer-textarea"]')
    await setEditorText(wrapper, 'hello world')
    await textarea.trigger('keydown', { key: 'Enter' })
    const sends = sentDrafts(wrapper)
    expect(sends.length).toBeGreaterThan(0)
    expect(nth(sends, 0).prompt).toBe('hello world')
    expect(nth(sends, 0).mode).toBe('plan')
    expect(typeof nth(sends, 0).model).toBe('string')
    expect(nth(sends, 0).skillIds).toEqual([])
    expect(typeof nth(sends, 0).effort).toBe('string')
  })

  describe('draft persistence', () => {
    it.each([
      { sessionId: null, stoppable: false },
      { sessionId: 'session-1', stoppable: false },
      { sessionId: 'session-1', stoppable: true },
    ])('preserves unsent text but clears sent text across remounts (%j)', async (props) => {
      const wrapper = mountInput(props)
      await setEditorText(wrapper, 'Send this once')
      wrapper.unmount()

      const restored = mountInput(props)
      await flushPromises()
      expect(editorText(restored)).toBe('Send this once')
      await restored.get('[data-testid="composer-send"]').trigger('click')
      expect(sentDrafts(restored)[0]?.prompt).toBe('Send this once')
      expect(readStored(chatDraft(`ws-1-${props.sessionId ?? 'default'}-native`))).toBeNull()
      restored.unmount()

      const remounted = mountInput(props)
      await flushPromises()
      expect(editorText(remounted)).toBe('')
      remounted.unmount()
    })

    it.each([
      ['native', 'codex'],
      ['codex', 'claude'],
      ['claude', 'native'],
    ] as const)('does not resurrect sent text after switching from %s to %s', async (from, to) => {
      enableCodex()
      writeStored(chatDraft('ws-2-default-native'), 'Unrelated draft')
      const wrapper = mountInput({ harnessId: from })
      await flushPromises()
      await setEditorText(wrapper, 'Initial draft')
      await wrapper.get(`[data-testid="composer-mode-${to}-build"]`).trigger('click')
      expect(editorText(wrapper)).toBe('Initial draft')
      wrapper.unmount()

      const restored = mountInput({ harnessId: to })
      await flushPromises()
      expect(editorText(restored)).toBe('Initial draft')
      await setEditorText(restored, 'Initial draft, edited')
      await restored.get('[data-testid="composer-send"]').trigger('click')
      expect(sentDrafts(restored)[0]?.prompt).toBe('Initial draft, edited')
      restored.unmount()

      for (const harnessId of [from, to]) {
        const remounted = mountInput({ harnessId })
        await flushPromises()
        expect(editorText(remounted)).toBe('')
        remounted.unmount()
      }
      expect(readStored(chatDraft('ws-2-default-native'))).toBe('Unrelated draft')
    })
  })

  it('uses controlled scheduled-task state without chat cache/default side effects or send controls', async () => {
    const harness = useHarnessStore()
    harness.agentConfigs = [
      {
        agent: 'build',
        mode: 'primary',
        description: '',
        model: 'default/model',
        effort: 'high',
        inherit_model: false,
        effort_strategy: 'fixed',
      },
    ]
    harness.composerDirty = false
    writeStored(chatDraft('ws-1-default-native'), 'old chat draft')
    const wrapper = mountInput({
      task: composerTask({ prompt: 'task prompt' }),
      mode: 'build',
      model: '',
      effort: '',
      skillOptions: [],
    })
    await vi.waitFor(() => {
      expect(nativeModelsMock).toHaveBeenCalled()
      expect(wrapper.get('[data-testid="composer-model-trigger"]').text()).not.toContain('Loading')
    })
    expect(listAgentConfigsMock).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="task-prompt"]').attributes('aria-label')).toBe(
      'Scheduled task prompt',
    )
    expect(wrapper.find('[data-testid="composer-send"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="composer-context-usage"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="composer-model-trigger"]').text()).toContain('Agent default')
    expect(wrapper.emitted('update:model')).toBeUndefined()
    expect(wrapper.emitted('update:effort')).toBeUndefined()
    expect(harness.composerDirty).toBe(false)

    await setEditorText(wrapper, 'edited task prompt')
    expect(wrapper.emitted('update:prompt')?.slice(-1)[0]).toEqual(['edited task prompt'])
    expect(readStored(chatDraft('ws-1-default-native'))).toBe('old chat draft')
    wrapper.unmount()
    expect(readStored(chatDraft('ws-1-default-native'))).toBe('old chat draft')
  })

  it('attaches a skill from the slash picker and includes it on send', async () => {
    const wrapper = mountInput({
      skillOptions: [
        {
          id: 'skill-1',
          name: 'Lint rules',
          description: 'Always lint',
          plugin_id: 'plugin-1',
          plugin_name: 'Team tools',
          scope: 'personal',
        },
      ],
    })
    await vi.waitFor(() => {
      expect(nativeModelsMock).toHaveBeenCalled()
    })

    const textarea = wrapper.get('[data-testid="composer-textarea"]')
    await setEditorText(wrapper, '/Lin')
    editorCursor(wrapper, 4)
    await textarea.trigger('input')
    expect(wrapper.find('[role="listbox"]').text()).toContain('Lint rules')
    await textarea.trigger('keydown', { key: 'Enter' })
    expect(wrapper.text()).toContain('Lint rules')
    expect(wrapper.findAll('[data-testid="composer-skill-chip-skill-1"]')).toHaveLength(1)

    await setEditorText(wrapper, 'use skills')
    await textarea.trigger('keydown', { key: 'Enter' })
    const sends = sentDrafts(wrapper)
    expect(sends.length).toBeGreaterThan(0)
    expect(nth(sends, 0).skillIds).toEqual(['skill-1'])
  })

  it('blocks steering while stopping and preserves the draft', async () => {
    const wrapper = mountInput({ stoppable: true })
    await setEditorText(wrapper, 'keep this draft')
    await wrapper.setProps({ run: { stoppable: true, stopping: true } })

    expect(wrapper.get('[data-testid="composer-stop"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="composer-send"]').attributes('disabled')).toBeDefined()
    expect(editorText(wrapper)).toBe('keep this draft')

    await wrapper.setProps({ run: { stoppable: true, stopping: false } })
    expect(wrapper.get('[data-testid="composer-send"]').attributes('disabled')).toBeUndefined()
  })

  it('opens the native file dialog when the paperclip is clicked', async () => {
    const wrapper = mountInput()
    const input = wrapper.find('[data-testid="composer-file-input"]')
    expect(input.exists()).toBe(true)
    expect((input.element as HTMLInputElement).multiple).toBe(true)
    const clickSpy = vi
      .spyOn(input.element as HTMLInputElement, 'click')
      .mockImplementation(() => undefined)
    await wrapper.find('[data-testid="composer-attach"]').trigger('click')
    expect(clickSpy).toHaveBeenCalledTimes(1)
    clickSpy.mockRestore()
  })

  describe('while a run is active (steering)', () => {
    function editor(wrapper: VueWrapper) {
      return wrapper.get('[data-testid="composer-textarea"]')
    }

    it('locks the pickers that only apply at run start but keeps attach usable', () => {
      const wrapper = mountInput({ stoppable: true })

      expect(
        wrapper.get('[data-testid="composer-mode-trigger"]').attributes('disabled'),
      ).toBeDefined()
      expect(
        wrapper.get('[data-testid="composer-model-trigger"]').attributes('disabled'),
      ).toBeDefined()
      expect(wrapper.get('[data-testid="composer-attach"]').attributes('disabled')).toBeUndefined()
    })

    it('turns the primary action into Send once there is text, keeping a compact Stop', async () => {
      const wrapper = mountInput({ stoppable: true })
      await setEditorText(wrapper, 'Use pnpm instead')

      const send = wrapper.get('[data-testid="composer-send"]')
      expect(send.classes()).toContain('bg-primary')
      expect(send.attributes('disabled')).toBeUndefined()
      expect(send.attributes('title')).toBe('Steer the agent')
      const stops = wrapper.findAll('[data-testid="composer-stop"]')
      expect(stops).toHaveLength(1)
      expect(nth(stops, 0).classes()).not.toContain('bg-primary')

      await nth(stops, 0).trigger('click')
      expect(wrapper.emitted('stop')).toHaveLength(1)
      expect(editorText(wrapper)).toBe('Use pnpm instead')

      await send.trigger('click')
      expect(sentDrafts(wrapper)[0]).toMatchObject({ prompt: 'Use pnpm instead', mode: 'build' })
      expect(editorText(wrapper)).toBe('')
      // Back to the empty state: the primary action is Stop again.
      expect(wrapper.find('[data-testid="composer-send"]').exists()).toBe(false)
      expect(wrapper.findAll('[data-testid="composer-stop"]')).toHaveLength(1)
    })

    it('sends on Enter and keeps Shift+Enter for newlines', async () => {
      const wrapper = mountInput({ stoppable: true })
      await setEditorText(wrapper, 'steer me')

      await editor(wrapper).trigger('keydown', { key: 'Enter', shiftKey: true })
      expect(wrapper.emitted('send')).toBeUndefined()

      await editor(wrapper).trigger('keydown', { key: 'Enter' })
      expect(wrapper.emitted('send')).toHaveLength(1)
      expect(sentDrafts(wrapper)[0]?.prompt).toBe('steer me')
    })

    it('blocks a second send, not stop, while a message is on its way', async () => {
      const wrapper = mountInput({ stoppable: true, sending: true })
      await setEditorText(wrapper, 'steer me')

      expect(wrapper.get('[data-testid="composer-send"]').attributes('disabled')).toBeDefined()
      await editor(wrapper).trigger('keydown', { key: 'Enter' })
      expect(wrapper.emitted('send')).toBeUndefined()
      await wrapper.get('[data-testid="composer-stop"]').trigger('click')
      expect(wrapper.emitted('stop')).toHaveLength(1)
    })

    it('goes on writing, but sends nothing, while the workspace cannot take prompts', async () => {
      const wrapper = mountInput({
        stoppable: true,
        disabled: true,
        busyMessage: 'Workspace is not ready for prompts.',
        sessionId: 'session-1',
      })
      await flushPromises()
      expect(editor(wrapper).attributes('contenteditable')).not.toBe('false')
      expect(wrapper.text()).toContain('Workspace is not ready for prompts.')
      expect(wrapper.get('[data-testid="composer-attach"]').attributes('disabled')).toBeDefined()

      await setEditorText(wrapper, 'half a thought')
      expect(readStored(chatDraft('ws-1-session-1-native'))).toBe('half a thought')
      await editor(wrapper).trigger('keydown', { key: 'Enter' })
      expect(wrapper.get('[data-testid="composer-send"]').attributes('disabled')).toBeDefined()
      expect(wrapper.emitted('send')).toBeUndefined()
      expect(editorText(wrapper)).toBe('half a thought')
    })

    it('takes no text while a text would belong nowhere', () => {
      const wrapper = mountInput({ disabled: true, locked: true })
      expect(editor(wrapper).attributes('contenteditable')).toBe('false')
    })

    it('adds a returned text to what was written meanwhile, and saves both', async () => {
      const wrapper = mountInput({ stoppable: true, sessionId: 'session-1' })
      await flushPromises()
      await setEditorText(wrapper, 'first')
      const unsent = useUnsentMessageStore()
      unsent.giveBack('session-2', { prompt: 'of another chat', skillIds: [] })
      unsent.giveBack('session-1', { prompt: 'second', skillIds: [] })
      await flushPromises()

      expect(editorText(wrapper)).toBe('first\n\nsecond')
      expect(readStored(chatDraft('ws-1-session-1-native'))).toBe('first\n\nsecond')
      wrapper.unmount()
    })

    it('offers to load the models again after they could not be loaded', async () => {
      nativeModelsMock.mockRejectedValue(new ConnectionError())
      const wrapper = mountInput({ sessionId: 'session-1' })
      await flushPromises()
      await setEditorText(wrapper, 'Refactor auth')
      const retry = wrapper.get('[data-testid="composer-models-retry"]')

      nativeModelsMock.mockResolvedValue([
        buildProviderModel({ id: 'openrouter/model-big', name: 'Big' }),
      ])
      await retry.trigger('click')
      await flushPromises()

      expect(wrapper.find('[data-testid="composer-models-retry"]').exists()).toBe(false)
      expect(editorText(wrapper)).toBe('Refactor auth')
      await editor(wrapper).trigger('keydown', { key: 'Enter' })
      expect(sentDrafts(wrapper)[0]?.prompt).toBe('Refactor auth')
      wrapper.unmount()
    })

    it('shows a message that did not get through with its skills again', async () => {
      const wrapper = mountInput({
        sessionId: 'session-1',
        skillOptions: [
          {
            id: 'skill-1',
            name: 'Linear',
            description: '',
            plugin_id: 'plugin-1',
            plugin_name: 'Team tools',
            scope: 'personal',
          },
        ],
      })
      const unsent = useUnsentMessageStore()
      const message = { prompt: 'Refactor auth', skillIds: ['skill-1'] }
      unsent.giveBack('session-1', message)
      await flushPromises()
      await editor(wrapper).trigger('keydown', { key: 'Enter' })
      expect(sentDrafts(wrapper)[0]?.prompt).toBe('Refactor auth')
      expect(editorText(wrapper)).toBe('')
      expect(wrapper.find('[data-testid="composer-skill-chip-skill-1"]').exists()).toBe(false)

      unsent.giveBack('session-1', message)
      await flushPromises()

      expect(editorText(wrapper)).toBe('Refactor auth')
      expect(readStored(chatDraft('ws-1-session-1-native'))).toBe('Refactor auth')
      expect(wrapper.findAll('[data-testid="composer-skill-chip-skill-1"]')).toHaveLength(1)
    })
  })

  describe('send later (split send button)', () => {
    beforeEach(() => {
      vi.useFakeTimers({ toFake: ['Date'] })
      // Wednesday, 18 Nov 2026, 14:20 local time.
      vi.setSystemTime(new Date(2026, 10, 18, 14, 20))
    })

    afterEach(() => {
      vi.useRealTimers()
    })

    const linear = {
      id: 'skill-1',
      name: 'Linear',
      description: '',
      plugin_id: 'plugin-1',
      plugin_name: 'Team tools',
      scope: 'personal' as const,
    }

    it('schedules the draft with its run options and clears the composer', async () => {
      const wrapper = mountInput({ sessionId: 'session-1', skillOptions: [linear] })
      await flushPromises()
      useUnsentMessageStore().giveBack('session-1', { prompt: 'Ship it', skillIds: ['skill-1'] })
      await flushPromises()

      await wrapper.get('[data-testid="send-later-tomorrow"]').trigger('click')

      expect(wrapper.emitted('schedule')).toEqual([
        [
          {
            prompt: 'Ship it',
            mode: 'build',
            model: 'openrouter/model-big',
            skillIds: ['skill-1'],
            effort: 'high',
            harnessId: 'native',
          },
          new Date(2026, 10, 19, 9, 0),
        ],
      ])
      expect(wrapper.emitted('send')).toBeUndefined()
      expect(editorText(wrapper)).toBe('')
      expect(wrapper.find('[data-testid="composer-skill-chip-skill-1"]').exists()).toBe(false)
      expect(readStored(chatDraft('ws-1-session-1-native'))).toBeNull()
      wrapper.unmount()
    })

    it('does not schedule an empty draft', async () => {
      const wrapper = mountInput()
      await flushPromises()

      await wrapper.get('[data-testid="send-later-tomorrow"]').trigger('click')

      expect(wrapper.emitted('schedule')).toBeUndefined()
      wrapper.unmount()
    })
  })
})

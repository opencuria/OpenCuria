import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import HarnessMessageView from './HarnessMessageView.vue'
import type { HarnessMessage, HarnessSession } from '@opencuria/chat-core/harness'
import { invalidateProviderCatalog } from '@/services/providerCatalog'
import { useHarnessStore } from '@/stores/harness'
import { useSkillStore } from '@/stores/skills'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { editOf } from '@opencuria/chat-core/unsentMessages'
import { nth } from '@/components/queries.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listEngineModels: vi.fn().mockResolvedValue([
      { id: 'acme/think', name: 'Think', provider: 'acme', reasoning_efforts: ['low', 'high'] },
      { id: 'acme/other', name: 'Other', provider: 'acme', reasoning_efforts: ['low', 'high'] },
    ]),
    listRecentModels: vi.fn().mockResolvedValue([]),
  }
})

vi.mock('@/components/common/LoadingSpinner.vue', () => ({
  default: { template: '<span class="loading-stub" />' },
}))

vi.mock('./HarnessMarkdown.vue', () => ({
  default: {
    props: ['text', 'compact', 'onPrimary'],
    template:
      '<div class="markdown-stub" :data-on-primary="String(onPrimary ?? false)">{{ text }}</div>',
  },
}))

function makeUser(overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: 'user-1',
    session_id: 'session-1',
    role: 'user',
    content: 'original prompt',
    parts: [],
    ...overrides,
  }
}

function seedSkills(): void {
  useSkillStore().skills = [
    {
      id: 'skill-1',
      name: 'Lint rules',
      description: 'Always lint',
      plugin_id: 'plugin-1',
      plugin_name: 'Team tools',
      scope: 'personal',
    },
  ]
}

function seedSession(overrides: Partial<HarnessSession> = {}): void {
  useHarnessStore().sessions = [
    {
      summary: '',
      skill_ids: [],
      unread: false,
      manual_unread: false,
      needs_attention: false,
      attention_kind: '',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      id: 'session-1',
      workspace_id: 'ws-1',
      harness_id: 'native',
      parent_id: null,
      title: 'Chat',
      mode: 'build',
      agent_name: 'build',
      model: 'acme/think',
      reasoning_effort: 'high',
      status: 'idle',
      cost: 0,
      tokens: {},
      ...overrides,
    },
  ]
}

function makeAssistant(overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: 'assistant-1',
    session_id: 'session-1',
    role: 'assistant',
    content: 'answer',
    parts: [],
    ...overrides,
  }
}

describe('HarnessMessageView edit/fork', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    invalidateProviderCatalog()
  })

  it('shows edit but no fork for persisted user messages', () => {
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeUser() },
    })

    expect(wrapper.find('[data-testid="message-edit"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="message-fork"]').exists()).toBe(false)
  })

  it('shows fork but no edit under assistant messages', () => {
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeAssistant() },
    })

    expect(wrapper.find('[data-testid="message-edit"]').exists()).toBe(false)
    expect(
      wrapper.get('[data-testid="message-footer"]').find('[data-testid="message-fork"]').exists(),
    ).toBe(true)
  })

  it('goes on with an edit that did not reach the server', async () => {
    seedSession()
    const wrapper = mount(HarnessMessageView, { props: { message: makeUser() } })
    await useUnsentMessageStore()
      .deliver(editOf('session-1', 'user-1'), { prompt: 'better prompt' }, () =>
        Promise.reject(new Error('down')),
      )
      .catch(() => undefined)

    await wrapper.get('[data-testid="message-edit"]').trigger('click')
    const input = '[data-testid="message-edit-input"]'
    expect(wrapper.get<HTMLTextAreaElement>(input).element.value).toBe('better prompt')

    // Cancelling gives it up.
    await wrapper.get('[data-testid="message-edit-cancel"]').trigger('click')
    await wrapper.get('[data-testid="message-edit"]').trigger('click')
    expect(wrapper.get<HTMLTextAreaElement>(input).element.value).toBe('original prompt')
  })

  it('keeps an open edit while the workspace is away', async () => {
    const wrapper = mount(HarnessMessageView, { props: { message: makeUser() } })
    await wrapper.get('[data-testid="message-edit"]').trigger('click')
    await wrapper.get('[data-testid="message-edit-input"]').setValue('better prompt')
    await wrapper.setProps({ disabled: true })
    await wrapper.get('[data-testid="message-edit-save"]').trigger('click')
    expect(wrapper.emitted('edit')).toBeUndefined()
    await wrapper.setProps({ disabled: false })
    await wrapper.get('[data-testid="message-edit-save"]').trigger('click')
    expect(wrapper.emitted('edit')?.[0]?.[1]).toBe('better prompt')
  })

  it('hides edit/fork while disabled (read-only or subagent)', () => {
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeUser(), disabled: true },
    })

    expect(wrapper.find('[data-testid="message-edit"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="message-fork"]').exists()).toBe(false)
  })

  it('keeps edit but hides fork while the session is busy', () => {
    const user = mount(HarnessMessageView, { props: { message: makeUser(), busy: true } })
    const assistant = mount(HarnessMessageView, {
      props: { message: makeAssistant(), busy: true },
    })

    expect(user.find('[data-testid="message-edit"]').exists()).toBe(true)
    expect(assistant.find('[data-testid="message-fork"]').exists()).toBe(false)
  })

  it('marks a message on its way and hides edit/fork without a backend row', async () => {
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeUser({ id: 'local-user-session-1-123' }) },
    })
    expect(wrapper.get('[data-testid="message-sending"]').text()).toBe('Sending…')

    expect(wrapper.find('[data-testid="message-edit"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="message-fork"]').exists()).toBe(false)

    await wrapper.setProps({ message: makeUser() })
    expect(wrapper.find('[data-testid="message-sending"]').exists()).toBe(false)
  })

  it('opens the editor on edit click and emits edit with the new text', async () => {
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeUser() },
    })

    await wrapper.get('[data-testid="message-edit"]').trigger('click')
    const input = wrapper.get('[data-testid="message-edit-input"]')
    expect((input.element as HTMLTextAreaElement).value).toBe('original prompt')

    await input.setValue('edited prompt')
    await wrapper.get('[data-testid="message-edit-save"]').trigger('click')

    expect(wrapper.emitted('edit')).toEqual([
      ['user-1', 'edited prompt', { model: '', effort: '' }],
    ])
    expect(wrapper.find('[data-testid="message-edit-input"]').exists()).toBe(false)
  })

  it('reruns an unchanged prompt but never blank text', async () => {
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeUser() },
    })

    await wrapper.get('[data-testid="message-edit"]').trigger('click')
    const input = wrapper.get('[data-testid="message-edit-input"]')
    await input.setValue('   ')
    expect(wrapper.get('[data-testid="message-edit-save"]').attributes('disabled')).toBeDefined()
    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('edit')).toBeUndefined()

    await input.setValue('original prompt')
    const save = wrapper.get('[data-testid="message-edit-save"]')
    expect(save.attributes('disabled')).toBeUndefined()
    await save.trigger('click')
    expect(wrapper.emitted('edit')).toEqual([
      ['user-1', 'original prompt', { model: '', effort: '' }],
    ])
  })

  it('asks before stopping a busy session and keeps editing on cancel', async () => {
    seedSession({ status: 'busy' })
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeUser(), busy: true },
      attachTo: document.body,
    })

    await wrapper.get('[data-testid="message-edit"]').trigger('click')
    await wrapper.get('[data-testid="message-edit-input"]').setValue('edited prompt')
    await wrapper.get('[data-testid="message-edit-save"]').trigger('click')
    await flushPromises()

    expect(wrapper.emitted('edit')).toBeUndefined()
    const cancel = document.querySelector<HTMLElement>(
      '[data-testid="message-edit-confirm-cancel"]',
    )
    expect(document.querySelector('[data-testid="message-edit-confirm"]')?.textContent).toContain(
      'Stop the running session?',
    )
    cancel?.click()
    await flushPromises()
    expect(document.querySelector('[data-testid="message-edit-confirm"]')).toBeNull()
    expect(wrapper.emitted('edit')).toBeUndefined()
    expect(wrapper.find('[data-testid="message-edit-input"]').exists()).toBe(true)

    await wrapper.get('[data-testid="message-edit-input"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    document.querySelector<HTMLElement>('[data-testid="message-edit-confirm-rerun"]')?.click()
    await flushPromises()

    expect(wrapper.emitted('edit')).toEqual([
      ['user-1', 'edited prompt', { model: 'acme/think', effort: 'high' }],
    ])
    expect(wrapper.find('[data-testid="message-edit-input"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('saves on Enter but not on Shift+Enter or during IME composition', async () => {
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeUser() },
    })

    await wrapper.get('[data-testid="message-edit"]').trigger('click')
    const input = wrapper.get('[data-testid="message-edit-input"]')
    await input.setValue('edited prompt')

    await input.trigger('keydown', { key: 'Enter', shiftKey: true })
    expect(wrapper.emitted('edit')).toBeUndefined()

    await input.trigger('keydown', { key: 'Enter', isComposing: true })
    expect(wrapper.emitted('edit')).toBeUndefined()

    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('edit')).toEqual([
      ['user-1', 'edited prompt', { model: '', effort: '' }],
    ])
  })

  it('renders skill pills with resolved names, composer style', () => {
    seedSkills()
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeUser({ skill_ids: ['skill-1'] }) },
    })

    const pills = wrapper.findAll('[data-testid="message-skill-pill"]')
    expect(wrapper.find('[data-testid="message-skills"]').exists()).toBe(true)
    expect(pills).toHaveLength(1)
    expect(nth(pills, 0).text()).toContain('Lint rules')
    expect(nth(pills, 0).classes()).toContain('bg-primary/10')
    expect(nth(pills, 0).classes()).toContain('text-primary')
  })
})

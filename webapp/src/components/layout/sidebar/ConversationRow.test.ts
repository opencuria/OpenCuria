import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ConversationRow from './ConversationRow.vue'
import type { HarnessConversation } from '@opencuria/chat-core/harness'
import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import { present } from '@/components/queries.fixtures'

const dropdownStubs = {
  Tooltip: { template: '<div><slot /></div>' },
  TooltipContent: { template: '<div><slot /></div>' },
  TooltipTrigger: { template: '<div><slot /></div>' },
  ...dropdownMenuStubs,
  DropdownMenuItem: {
    props: ['disabled'],
    emits: ['click'],
    template:
      '<button type="button" :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
}

function makeConversation(overrides: Partial<HarnessConversation> = {}): HarnessConversation {
  return {
    harness_id: 'native',
    reasoning_effort: '',
    manual_unread: false,
    needs_attention: false,
    attention_kind: '',
    session_id: 's-1',
    workspace_id: 'ws-1',
    workspace_name: 'Alpha',
    title: 'First chat',
    status: 'idle',
    mode: 'build',
    agent_name: 'build',
    model: '',
    unread: false,
    updated_at: new Date().toISOString(),
    last_message_at: new Date().toISOString(),
    ...overrides,
  }
}

function mountRow(
  overrides: Partial<HarnessConversation> = {},
  props: Record<string, unknown> = {},
) {
  return mount(ConversationRow, {
    props: { conversation: makeConversation(overrides), ...props },
    global: { stubs: dropdownStubs },
  })
}

describe('ConversationRow', () => {
  it('shows an unread dot for unread idle chats', () => {
    const wrapper = mountRow({ unread: true })

    expect(wrapper.find('[data-testid="unread-dot"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="busy-spinner"]').exists()).toBe(false)
  })

  it.each(['question', 'permission', 'both'] as const)(
    'prioritizes %s gates over the inbox result symbol',
    (attention_kind) => {
      const wrapper = mountRow(
        { unread: true, needs_attention: true, attention_kind },
        { inbox: true },
      )
      expect(wrapper.find('[data-testid="attention-icon"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="attention-edge"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="inbox-result-icon"]').exists()).toBe(false)
    },
  )

  it('shows a spinner instead of an unread dot while busy', () => {
    const wrapper = mountRow({ status: 'busy', unread: true })

    expect(wrapper.find('[data-testid="busy-spinner"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="unread-dot"]').exists()).toBe(false)
  })

  it('shows an attention icon instead of the busy spinner', () => {
    const wrapper = mountRow({
      status: 'busy',
      needs_attention: true,
      attention_kind: 'permission',
    })

    expect(wrapper.find('[data-testid="attention-icon"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="busy-spinner"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="conversation-row"]').text()).toContain('First chat')
  })

  it('renames via the row menu and confirms with Enter', async () => {
    const wrapper = mountRow()

    const rename = wrapper.findAll('button').find((button) => button.text().includes('Rename'))
    expect(rename).toBeTruthy()
    await present(rename).trigger('click')

    const input = wrapper.get('[data-testid="conversation-rename-input"]')
    await input.setValue('Renamed chat')
    await input.trigger('keydown.enter')

    expect(wrapper.emitted('rename')?.[0]?.[1]).toBe('Renamed chat')
  })

  it('disables mutations but keeps navigation and read state available', async () => {
    const wrapper = mountRow({}, { actionsDisabled: true })
    const rename = present(wrapper.findAll('button').find((button) => button.text() === 'Rename'))
    const remove = present(wrapper.findAll('button').find((button) => button.text() === 'Delete'))

    expect(rename.attributes('disabled')).toBeDefined()
    expect(remove.attributes('disabled')).toBeDefined()
    await rename.trigger('click')
    await remove.trigger('click')
    expect(wrapper.find('[data-testid="conversation-rename-input"]').exists()).toBe(false)
    expect(wrapper.emitted('delete')).toBeUndefined()

    await wrapper.get('[data-testid="conversation-row"]').trigger('click')
    await wrapper.get('[data-testid="conversation-row"]').trigger('keydown.enter')
    expect(wrapper.emitted('select')).toHaveLength(2)
    await wrapper.get('[data-testid="mark-unread-item"]').trigger('click')
    expect(wrapper.emitted('mark-unread')).toHaveLength(1)
  })

  it('closes an in-progress rename when workspace actions become disabled', async () => {
    const wrapper = mountRow()
    await present(wrapper.findAll('button').find((button) => button.text() === 'Rename')).trigger(
      'click',
    )
    await wrapper.get('[data-testid="conversation-rename-input"]').setValue('Renamed')
    await wrapper.setProps({ actionsDisabled: true })

    expect(wrapper.find('[data-testid="conversation-rename-input"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="conversation-row"]').exists()).toBe(true)
    expect(wrapper.emitted('rename')).toBeUndefined()
  })
})

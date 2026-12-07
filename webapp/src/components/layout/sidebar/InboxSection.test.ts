import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { HarnessConversation } from '@opencuria/chat-core/harness'
import { buildHarnessConversation } from '@opencuria/chat-core/harness.fixtures'

import InboxSection from './InboxSection.vue'
import { ConversationRowStub, workspaceTransitions } from './sidebarRows.fixtures'

vi.mock('@/stores/workspaces', async () => {
  const { workspaceTransitions: store } = await import('./sidebarRows.fixtures')
  return { useWorkspaceStore: () => store }
})

function mountInbox(conversations: HarnessConversation[], activeSessionId: string | null = null) {
  return mount(InboxSection, {
    props: { conversations, activeSessionId },
    global: { stubs: { ConversationRow: ConversationRowStub } },
  })
}

beforeEach(() => {
  workspaceTransitions.labels = {}
})

describe('InboxSection', () => {
  it('stays hidden without waiting chats', () => {
    expect(mountInbox([]).find('[data-testid="inbox-section"]').exists()).toBe(false)
  })

  it('counts and lists the waiting chats, marking the open one', () => {
    const wrapper = mountInbox(
      [
        buildHarnessConversation({ session_id: 'a', title: 'Needs approval' }),
        buildHarnessConversation({ session_id: 'b', title: 'Done' }),
      ],
      'b',
    )
    expect(wrapper.get('[data-testid="inbox-count"]').text()).toBe('2')
    const rows = wrapper.findAllComponents(ConversationRowStub)
    expect(rows.map((row) => row.props('active'))).toEqual([false, true])
    expect(rows.every((row) => row.props('inbox') === '' || row.props('inbox') === true)).toBe(true)
  })

  it('disables row actions while the chat workspace changes state', () => {
    workspaceTransitions.labels = { 'ws-busy': 'Capturing' }
    const wrapper = mountInbox([
      buildHarnessConversation({ session_id: 'a', workspace_id: 'ws-busy' }),
      buildHarnessConversation({ session_id: 'b', workspace_id: 'ws-idle' }),
    ])
    const rows = wrapper.findAllComponents(ConversationRowStub)
    expect(rows.map((row) => row.props('actionsDisabled'))).toEqual([true, false])
  })

  it('passes every row event on', async () => {
    const conversation = buildHarnessConversation()
    const wrapper = mountInbox([conversation])
    for (const action of ['select', 'rename', 'delete', 'read', 'unread']) {
      await wrapper.get(`.${action}`).trigger('click')
    }
    expect(wrapper.emitted('select')).toEqual([[conversation]])
    expect(wrapper.emitted('rename')).toEqual([[conversation, 'Renamed']])
    expect(wrapper.emitted('delete')).toEqual([[conversation]])
    expect(wrapper.emitted('mark-read')).toEqual([[conversation]])
    expect(wrapper.emitted('mark-unread')).toEqual([[conversation]])
  })
})

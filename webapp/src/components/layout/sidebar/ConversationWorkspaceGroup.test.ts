import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { Workspace } from '@opencuria/client/types/workspaces'
import type { WorkspaceConversationGroup } from '@opencuria/chat-core/conversationGroups'
import { buildHarnessConversation } from '@opencuria/chat-core/harness.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

import ConversationWorkspaceGroup from './ConversationWorkspaceGroup.vue'
import { ConversationRowStub, workspaceTransitions } from './sidebarRows.fixtures'

vi.mock('@/stores/workspaces', async () => {
  const { workspaceTransitions: store } = await import('./sidebarRows.fixtures')
  return { useWorkspaceStore: () => store }
})

function group(
  chatCount: number,
  workspace: Partial<Workspace> | null = {},
  online = true,
): WorkspaceConversationGroup<Workspace> {
  return {
    workspaceId: 'ws-1',
    name: 'Alpha',
    online,
    workspace: workspace ? buildWorkspace({ id: 'ws-1', ...workspace }) : null,
    conversations: Array.from({ length: chatCount }, (_, index) =>
      buildHarnessConversation({ session_id: `s${String(index)}`, title: `Chat ${String(index)}` }),
    ),
  }
}

function mountGroup(
  rows: WorkspaceConversationGroup<Workspace>,
  activeSessionId: string | null = null,
) {
  const wrapper = mount(ConversationWorkspaceGroup, {
    props: {
      group: rows,
      activeSessionId,
      activeWorkspaceId: 'ws-1',
      'onUpdate:collapsed': (value: boolean) => wrapper.setProps({ collapsed: value }),
    },
    global: { stubs: { ConversationRow: ConversationRowStub } },
  })
  return wrapper
}

function titles(wrapper: ReturnType<typeof mountGroup>): string[] {
  return wrapper.findAll('.conversation').map((row) => row.text())
}

function status(wrapper: ReturnType<typeof mountGroup>): string {
  return wrapper.get('[data-testid="workspace-row"]').attributes('title') ?? ''
}

beforeEach(() => {
  workspaceTransitions.labels = {}
})

describe('ConversationWorkspaceGroup', () => {
  it('pages through chats four at a time', async () => {
    const wrapper = mountGroup(group(6))
    expect(titles(wrapper)).toEqual(['Chat 0', 'Chat 1', 'Chat 2', 'Chat 3'])
    const more = wrapper.get('[data-testid="show-more-chats"]')
    expect(more.text()).toBe('Show 2 more chats')
    await more.trigger('click')
    expect(titles(wrapper)).toHaveLength(6)
    expect(wrapper.find('[data-testid="show-more-chats"]').exists()).toBe(false)
    expect(mountGroup(group(5)).get('[data-testid="show-more-chats"]').text()).toBe(
      'Show 1 more chat',
    )
  })

  it('reveals the page of an older open chat', () => {
    const wrapper = mountGroup(group(10), 's9')
    expect(titles(wrapper)).toHaveLength(10)
    expect(wrapper.findAllComponents(ConversationRowStub)[9]?.props('active')).toBe(true)
    expect(titles(mountGroup(group(10), 's5'))).toHaveLength(8)
    expect(titles(mountGroup(group(10), 's4'))).toHaveLength(8)
    expect(titles(mountGroup(group(10), 's3'))).toHaveLength(4)
  })

  it('names the workspace state by precedence', () => {
    expect(status(mountGroup(group(0)))).toBe('Alpha — Online')
    expect(status(mountGroup(group(0, {}, false)))).toBe('Alpha — Offline')
    const stopped = mountGroup(group(0, { status: 'stopped' }))
    expect(status(stopped)).toBe('Alpha — Stopped')
    expect(stopped.find('[data-testid="workspace-stopped"]').exists()).toBe(true)
    const creating = mountGroup(group(0, { status: 'creating' }))
    expect(status(creating)).toBe('Alpha — In progress')
    expect(creating.find('[data-testid="workspace-busy"]').exists()).toBe(true)
    workspaceTransitions.labels = { 'ws-1': 'Stopping…' }
    expect(status(mountGroup(group(0, { status: 'stopped' })))).toBe('Alpha — Stopping…')
    const offline = mountGroup(group(0, { runner_online: false, has_active_session: true }))
    expect(status(offline)).toBe('Alpha — Runner offline')
    expect(offline.find('[data-testid="workspace-busy"]').exists()).toBe(false)
  })

  it('spins while an agent works and disables rows during a transition', () => {
    const rows = group(1)
    const first = rows.conversations[0]
    if (first) first.status = 'busy'
    expect(mountGroup(rows).find('[data-testid="workspace-busy"]').exists()).toBe(true)
    expect(mountGroup(group(1)).find('[data-testid="workspace-busy"]').exists()).toBe(false)
    workspaceTransitions.labels = { 'ws-1': 'Capturing' }
    expect(mountGroup(group(1)).getComponent(ConversationRowStub).props('actionsDisabled')).toBe(
      true,
    )
  })

  it('opens the workspace, collapses and says when it has no chats', async () => {
    const wrapper = mountGroup(group(0))
    expect(wrapper.text()).toContain('No chats yet')
    await wrapper.get('[data-testid="workspace-row"]').trigger('click')
    expect(wrapper.emitted('open')).toEqual([['ws-1']])
    const toggle = wrapper.get('[data-testid="workspace-collapse-toggle"]')
    expect(toggle.attributes('aria-label')).toBe('Collapse workspace Alpha')
    await toggle.trigger('click')
    expect(wrapper.props('collapsed')).toBe(true)
    expect(toggle.attributes('aria-label')).toBe('Expand workspace Alpha')
  })

  it('passes row events on', async () => {
    const rows = group(1)
    const wrapper = mountGroup(rows)
    await wrapper.get('.select').trigger('click')
    await wrapper.get('.rename').trigger('click')
    expect(wrapper.emitted('select')).toEqual([[rows.conversations[0]]])
    expect(wrapper.emitted('rename')).toEqual([[rows.conversations[0], 'Renamed']])
  })
})

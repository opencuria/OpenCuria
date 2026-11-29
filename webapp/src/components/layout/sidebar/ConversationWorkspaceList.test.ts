import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount, mount } from '@vue/test-utils'
import { useWorkspaceStore } from '@/stores/workspaces'
import ConversationWorkspaceList from './ConversationWorkspaceList.vue'
import { WorkspaceOperation, WorkspaceStatus } from '@/types'
import type { Workspace } from '@/types'
import type { HarnessConversation } from '@opencuria/chat-core/harness'

enableAutoUnmount(afterEach)
beforeEach(() => setActivePinia(createPinia()))

const stubs = {
  Tooltip: { template: '<div><slot /></div>' },
  TooltipContent: true,
  TooltipTrigger: { template: '<div><slot /></div>' },
  DropdownMenu: { template: '<div><slot /></div>' },
  DropdownMenuTrigger: { template: '<div><slot /></div>' },
  DropdownMenuContent: { template: '<div><slot /></div>' },
  DropdownMenuItem: {
    props: ['disabled'],
    emits: ['click'],
    template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
}

function workspace(id: string, overrides: Partial<Workspace> = {}): Workspace {
  return {
    id,
    name: id,
    runner_id: 'runner',
    status: WorkspaceStatus.RUNNING,
    runner_online: true,
    active_operation: null,
    has_active_session: false,
    qemu_vcpus: null,
    qemu_memory_mb: null,
    qemu_disk_size_gb: null,
    desktop_width: 1920,
    desktop_height: 1080,
    created_by_id: 1,
    created_at: '2026-10-02T10:00:00Z',
    updated_at: '2026-10-02T10:00:00Z',
    last_activity_at: '2026-10-02T10:00:00Z',
    auto_stop_timeout_minutes: null,
    auto_stop_at: null,
    delete_requested_at: null,
    delete_started_at: null,
    delete_confirmed_at: null,
    delete_last_error: '',
    delete_attempt_count: 0,
    credential_ids: [],
    plugin_ids: [],
    credentials_present: false,
    intervention_required: false,
    lifecycle_diagnostic: '',
    disk_usage: null,
    base_image_name: null,
    base_image: null,
    pending_base_image: null,
    repos: [],
    guest_os: 'linux',
    windows_license: null,
    ...overrides,
  }
}

function chats(workspaceId: string, count: number): HarnessConversation[] {
  return Array.from({ length: count }, (_, index) => ({
    session_id: `${workspaceId}-${index}`,
    workspace_id: workspaceId,
    workspace_name: workspaceId,
    title: `${workspaceId} chat ${index}`,
    status: 'idle',
    mode: 'build',
    agent_name: 'build',
    model: '',
    unread: false,
    updated_at: '2026-10-02T10:00:00Z',
    last_message_at: new Date(Date.parse('2026-10-02T10:00:00Z') - index * 60_000).toISOString(),
  }))
}

function mountList(
  overrides: Partial<InstanceType<typeof ConversationWorkspaceList>['$props']> = {},
) {
  return mount(ConversationWorkspaceList, {
    props: {
      workspaces: [workspace('Alpha'), workspace('Beta')],
      conversations: [...chats('Alpha', 10), ...chats('Beta', 5)],
      totalCount: 2,
      activeSessionId: null,
      activeWorkspaceId: null,
      ...overrides,
    },
    global: { stubs },
  })
}

const groupSelector = (id: string) =>
  `[data-testid="workspace-conversation-group"][data-workspace-id="${id}"]`
const rows = '[data-testid="conversation-row"]'
const more = '[data-testid="show-more-chats"]'

describe('ConversationWorkspaceList', () => {
  it.each([
    { active_operation: WorkspaceOperation.CAPTURING_IMAGE },
    { intervention_required: true },
  ])('F080 reports offline instead of stale activity in sidebar: %j', (operation) => {
    const workspaces = [workspace('Alpha', { runner_online: false, ...operation })]
    useWorkspaceStore().workspaces = workspaces
    const wrapper = mountList({ workspaces, conversations: chats('Alpha', 1) })
    const alpha = wrapper.get(groupSelector('Alpha'))
    expect(alpha.get('[data-testid="workspace-row"]').attributes('title')).toBe(
      'Alpha — Runner offline',
    )
    expect(alpha.get('[data-testid="workspace-row"]').text()).toContain('Runner offline')
    expect(alpha.find('[data-testid="workspace-busy"]').exists()).toBe(false)
    expect(
      alpha
        .findAll('button')
        .find((button) => button.text() === 'Rename')!
        .attributes('disabled'),
    ).toBeDefined()
  })
  it('shows four newest chats per workspace without a global cap', async () => {
    const wrapper = mountList()
    const alpha = wrapper.get(groupSelector('Alpha'))
    const beta = wrapper.get(groupSelector('Beta'))
    expect(alpha.findAll(rows)).toHaveLength(4)
    expect(beta.findAll(rows)).toHaveLength(4)
    expect(alpha.findAll(rows).map((row) => row.attributes('aria-label'))).toEqual([
      'Open chat Alpha chat 0',
      'Open chat Alpha chat 1',
      'Open chat Alpha chat 2',
      'Open chat Alpha chat 3',
    ])
    await alpha.get(more).trigger('click')
    expect(alpha.findAll(rows)).toHaveLength(8)
    expect(beta.findAll(rows)).toHaveLength(4)
    expect(alpha.get(more).text()).toBe('Show 2 more chats')
    await alpha.get(more).trigger('click')
    expect(alpha.findAll(rows)).toHaveLength(10)
    expect(alpha.find(more).exists()).toBe(false)
    expect(beta.get(more).text()).toBe('Show 1 more chat')
    await beta.get(more).trigger('click')
    expect(beta.findAll(rows)).toHaveLength(5)
  })

  it('automatically reveals an older directly opened chat and marks it selected', async () => {
    const wrapper = mountList({ activeSessionId: 'Alpha-8', activeWorkspaceId: 'Alpha' })
    await nextTick()
    expect(wrapper.get(groupSelector('Alpha')).findAll(rows)).toHaveLength(10)
    expect(wrapper.get('[aria-label="Open chat Alpha chat 8"]').attributes('aria-selected')).toBe(
      'true',
    )
    expect(
      wrapper
        .get('[aria-label="Open workspace Alpha"]')
        .element.parentElement!.classList.contains('bg-primary/10'),
    ).toBe(true)
    expect(wrapper.get(groupSelector('Beta')).findAll(rows)).toHaveLength(4)
    await wrapper.setProps({ activeSessionId: 'Beta-4', activeWorkspaceId: 'Beta' })
    expect(wrapper.get(groupSelector('Beta')).findAll(rows)).toHaveLength(5)
  })

  it('does not show history without a known running workspace', () => {
    const wrapper = mountList({
      workspaces: [],
      conversations: chats('Alpha', 1),
      activeWorkspaceId: 'Alpha',
    })
    expect(wrapper.find(groupSelector('Alpha')).exists()).toBe(false)
    expect(wrapper.text()).toContain('No running workspaces')
  })

  it('shows stopped history only in All workspaces, without unread controls in the sidebar', () => {
    const history = chats('Stopped', 2)
    history[0]!.unread = true
    const wrapper = mountList({
      workspaces: [workspace('Stopped', { status: WorkspaceStatus.STOPPED })],
      conversations: history,
    })
    expect(wrapper.find('[data-testid="workspace-conversation-group"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="mark-all-read"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('No running workspaces')
  })

  it('temporarily shows only the opened stopped workspace alongside running workspaces', async () => {
    const wrapper = mountList({
      workspaces: [
        workspace('Alpha'),
        workspace('Stopped', { status: WorkspaceStatus.STOPPED }),
        workspace('Other', { status: WorkspaceStatus.STOPPED }),
      ],
      conversations: [...chats('Stopped', 6), ...chats('Other', 1)],
      activeWorkspaceId: 'Stopped',
      activeSessionId: 'Stopped-5',
    })
    await nextTick()
    const stopped = wrapper.get(groupSelector('Stopped'))
    expect(stopped.findAll(rows)).toHaveLength(6)
    expect(stopped.get('[data-testid="workspace-stopped"]').text()).toBe('Stopped')
    expect(stopped.get('[data-testid="workspace-row"]').attributes('title')).toBe(
      'Stopped — Stopped',
    )
    expect(stopped.get('[data-testid="workspace-row"]').classes()).toContain(
      'text-muted-foreground',
    )
    expect(
      wrapper.get(groupSelector('Alpha')).find('[data-testid="workspace-stopped"]').exists(),
    ).toBe(false)
    expect(wrapper.find(groupSelector('Other')).exists()).toBe(false)

    await wrapper.setProps({ activeWorkspaceId: 'Other', activeSessionId: null })
    expect(wrapper.find(groupSelector('Stopped')).exists()).toBe(false)
    expect(wrapper.get(groupSelector('Other')).findAll(rows)).toHaveLength(1)
    await wrapper.setProps({ activeWorkspaceId: null })
    expect(wrapper.find(groupSelector('Other')).exists()).toBe(false)
    expect(wrapper.find(groupSelector('Alpha')).exists()).toBe(true)
  })

  it.each([
    { active_operation: WorkspaceOperation.CAPTURING_IMAGE },
    { intervention_required: true },
  ])('disables only transitioning workspace chat mutations: %j', async (transition) => {
    const workspaces = [workspace('Alpha', transition), workspace('Beta')]
    useWorkspaceStore().workspaces = workspaces
    const wrapper = mountList({
      workspaces,
      conversations: [...chats('Alpha', 1), ...chats('Beta', 1)],
    })
    for (const id of ['Alpha', 'Beta']) {
      const group = wrapper.get(groupSelector(id))
      for (const label of ['Rename', 'Delete']) {
        const action = group.findAll('button').find((button) => button.text() === label)!
        expect(action.attributes('disabled') !== undefined).toBe(id === 'Alpha')
      }
    }
    await wrapper.get(groupSelector('Alpha')).get(rows).trigger('click')
    expect(wrapper.emitted('select')?.[0]?.[0]).toMatchObject({ session_id: 'Alpha-0' })
  })
})

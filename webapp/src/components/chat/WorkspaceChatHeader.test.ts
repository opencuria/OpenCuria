import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import WorkspaceChatHeader from './WorkspaceChatHeader.vue'
import { WorkspaceStatus } from '@/types'
import type { WorkspaceDetail } from '@/types'
import type { HarnessSession } from '@opencuria/chat-core/harness'

const sidebarStubs = {
  SidebarTrigger: { template: '<button data-testid="sidebar-trigger" />' },
}

const dropdownStubs = {
  DropdownMenu: { template: '<div><slot /></div>' },
  DropdownMenuTrigger: { template: '<div><slot /></div>' },
  DropdownMenuContent: { template: '<div><slot /></div>' },
  DropdownMenuItem: {
    inheritAttrs: false,
    template:
      '<button type="button" v-bind="$attrs" :disabled="disabled" @click="$emit(\'select\'); $emit(\'click\')"><slot /></button>',
    props: ['disabled'],
  },
  DropdownMenuSeparator: { template: '<hr />' },
}

function makeWorkspace(): WorkspaceDetail {
  return {
    id: 'ws-1',
    name: 'Alpha workspace',
    status: WorkspaceStatus.RUNNING,
    runner_online: true,
    active_operation: null,
    created_at: '2026-01-01T00:00:00.000Z',
    updated_at: '2026-01-01T00:00:00.000Z',
  } as WorkspaceDetail
}

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return {
    id: 'session-1',
    workspace_id: 'ws-1',
    harness_id: 'native',
    parent_id: null,
    title: 'First chat',
    mode: 'build',
    agent_name: 'build',
    model: 'acme/think',
    reasoning_effort: 'high',
    status: 'idle',
    unread: false,
    cost: 0,
    tokens: {},
    ...overrides,
  }
}

function baseProps(overrides: Record<string, unknown> = {}) {
  return {
    workspace: makeWorkspace(),
    activeChatTitle: 'First chat',
    transitionLabel: null,
    autoStopLabel: null,
    runnerOffline: false,
    sidePanelOpen: false,
    processesActive: false,
    runningProcessCount: 0,
    canPrompt: true,
    ...overrides,
  }
}

function mountHeader(props: Record<string, unknown> = {}) {
  return mount(WorkspaceChatHeader, {
    props: baseProps(props),
    global: { stubs: { ...sidebarStubs, ...dropdownStubs } },
  })
}

describe('WorkspaceChatHeader', () => {

  it('renames the workspace inline', async () => {
    const wrapper = mountHeader()
    await wrapper.find('[data-testid="workspace-chat-header-name"]').trigger('click')
    const input = wrapper.find('[data-testid="workspace-chat-header-name-input"]')
    expect(input.exists()).toBe(true)
    await input.setValue('Beta workspace')
    await input.trigger('keydown.enter')
    expect(wrapper.emitted('save-workspace-name')?.[0]).toEqual(['Beta workspace'])
  })

  it('shows a stop action in the overflow menu for a running workspace', async () => {
    const wrapper = mountHeader()
    const stop = wrapper.find('[data-testid="workspace-chat-header-stop"]')
    expect(stop.exists()).toBe(true)
    expect(wrapper.find('[data-testid="workspace-chat-header-more"]').exists()).toBe(true)
    await stop.trigger('click')
    expect(wrapper.emitted('stop-workspace')).toEqual([[]])
  })

  it('shows a start action in the overflow menu for a stopped workspace', async () => {
    const stopped = makeWorkspace()
    stopped.status = WorkspaceStatus.STOPPED
    const wrapper = mountHeader({ workspace: stopped })
    expect(wrapper.find('[data-testid="workspace-chat-header-stop"]').exists()).toBe(false)
    const start = wrapper.find('[data-testid="workspace-chat-header-start"]')
    expect(start.exists()).toBe(true)
    await start.trigger('click')
    expect(wrapper.emitted('start-workspace')).toEqual([[]])
  })
  it('F079 captures a clean stopped workspace even though chat cannot run', async () => {
    const workspace = {
      ...makeWorkspace(),
      status: WorkspaceStatus.STOPPED,
      credentials_present: false,
    }
    const wrapper = mountHeader({ workspace, canPrompt: false })
    const capture = wrapper.get('[data-testid="workspace-chat-header-capture-image"]')
    expect(capture.attributes('disabled')).toBeUndefined()
    await capture.trigger('click')
    expect(wrapper.emitted('capture-image')).toEqual([[]])
    await wrapper.setProps({ workspace: { ...workspace, credentials_present: true } })
    expect(capture.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
  it('F080 prioritizes runner disconnect over an in-flight operation label', () => {
    const wrapper = mountHeader({ runnerOffline: true, transitionLabel: 'Capturing' })
    expect(wrapper.get('[data-testid="workspace-chat-header-status-trigger"]').text()).toBe(
      'Runner offline',
    )
    expect(
      wrapper.get('[data-testid="workspace-chat-header-capture-image"]').attributes('disabled'),
    ).toBeDefined()
    wrapper.unmount()
  })
  it('F081 never shows a green running indicator for failed or stopped workspaces', () => {
    for (const status of [
      WorkspaceStatus.STOPPED,
      WorkspaceStatus.FAILED,
      WorkspaceStatus.DELETE_FAILED,
    ]) {
      const wrapper = mountHeader({ workspace: { ...makeWorkspace(), status } })
      const dot = wrapper.get('[data-testid="workspace-chat-header-status"] span.rounded-full')
      expect(dot.classes()).not.toContain('bg-green-500')
      expect(
        wrapper.get('[data-testid="workspace-chat-header-capture-image"]').attributes('disabled'),
      )[status === WorkspaceStatus.STOPPED ? 'toBeUndefined' : 'toBeDefined']()
      wrapper.unmount()
    }
  })

  it('disables the power button while a transition is running', () => {
    const wrapper = mountHeader({ transitionLabel: 'Stopping…' })
    const stop = wrapper.find('[data-testid="workspace-chat-header-stop"]')
    expect(stop.exists()).toBe(true)
    expect(stop.attributes('disabled')).toBeDefined()
    expect(wrapper.emitted('stop-workspace')).toBeUndefined()
  })

  it('shows a back button and breadcrumb in a subagent session', async () => {
    const root = makeSession({ id: 'root', title: 'First chat' })
    const child = makeSession({
      id: 'child',
      parent_id: 'root',
      title: 'Explore auth',
      agent_name: 'explore',
    })
    const wrapper = mountHeader({
      activeChatTitle: 'Explore auth',
      chatLineage: [root, child],
    })

    const back = wrapper.find('[data-testid="workspace-chat-header-back-to-parent"]')
    expect(back.exists()).toBe(true)
    expect(back.attributes('title')).toBe('Back to First chat')
    expect(wrapper.find('[data-testid="workspace-chat-header-breadcrumb"]').exists()).toBe(true)
    const crumb = wrapper.find('[data-testid="workspace-chat-header-breadcrumb-item"]')
    expect(crumb.text()).toBe('First chat')
    expect(crumb.attributes('data-session-id')).toBe('root')
    expect(wrapper.find('[data-testid="workspace-chat-header-chat-title"]').text()).toBe(
      'Explore auth',
    )
    expect(wrapper.find('[data-testid="workspace-chat-header-agent-type"]').text()).toBe('Explorer')

    await back.trigger('click')
    expect(wrapper.emitted('open-session')).toEqual([['root']])

    await crumb.trigger('click')
    expect(wrapper.emitted('open-session')).toEqual([['root'], ['root']])
  })
})

it('disables actions including an already-open rename during capture', async () => {
  const wrapper = mountHeader()
  await wrapper.get('[data-testid="workspace-chat-header-name"]').trigger('click')
  await wrapper.setProps({ transitionLabel: 'Capturing', canPrompt: false })
  for (const id of [
    'new-chat',
    'toggle-processes',
    'more',
    'toggle-side-panel',
    'name-input',
    'name-save',
    'delete-workspace',
  ]) {
    expect(
      wrapper.get(`[data-testid="workspace-chat-header-${id}"]`).attributes('disabled'),
    ).toBeDefined()
  }
  await wrapper.get('[data-testid="workspace-chat-header-name-cancel"]').trigger('click')
  expect(
    wrapper.get('[data-testid="workspace-chat-header-name"]').attributes('disabled'),
  ).toBeDefined()
  wrapper.unmount()
})

describe('WorkspaceChatHeader workspace status', () => {
  const GIB = 1024 ** 3
  const popoverStubs = {
    Popover: { template: '<div><slot /></div>' },
    PopoverTrigger: { template: '<div><slot /></div>' },
    PopoverContent: { template: '<div data-testid="status-popover"><slot /></div>' },
    WorkspaceStatusPanel: {
      template: '<button data-testid="panel-increase-disk" @click="$emit(\'increase-disk\')" />',
    },
  }

  function mountWithDisk(usedGib: number, freeGib: number) {
    return mount(WorkspaceChatHeader, {
      props: baseProps({
        workspace: {
          ...makeWorkspace(),
          disk_usage: {
            used_bytes: usedGib * GIB,
            free_bytes: freeGib * GIB,
            total_bytes: (usedGib + freeGib) * GIB,
            observed_at: '2026-10-25T12:00:00Z',
          },
        },
      }),
      global: { stubs: { ...sidebarStubs, ...dropdownStubs, ...popoverStubs } },
    })
  }

  it('surfaces an almost full disk next to the status, escalating when full', async () => {
    const wrapper = mountWithDisk(18.6, 1.4)
    const alert = wrapper.get('[data-testid="workspace-chat-header-disk-alert"]')
    expect(alert.text()).toBe('Disk 93% full')
    expect(alert.classes()).toContain('text-amber-600')

    await wrapper.setProps({
      workspace: {
        ...makeWorkspace(),
        disk_usage: {
          used_bytes: 99 * GIB,
          free_bytes: GIB,
          total_bytes: 100 * GIB,
          observed_at: '',
        },
      },
    })
    expect(wrapper.get('[data-testid="workspace-chat-header-disk-alert"]').classes()).toContain(
      'text-destructive',
    )
  })
})

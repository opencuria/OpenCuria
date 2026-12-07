import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

import WorkspaceChatStatus from './WorkspaceChatStatus.vue'

const GIB = 1024 ** 3

const stubs = {
  Popover: {
    props: ['open'],
    emits: ['update:open'],
    template: '<div :data-open="String(open)"><slot /></div>',
  },
  PopoverTrigger: { template: '<div><slot /></div>' },
  PopoverContent: { template: '<div data-testid="status-popover"><slot /></div>' },
  WorkspaceStatusPanel: {
    template: '<button data-testid="panel-increase-disk" @click="$emit(\'increase-disk\')" />',
  },
}

interface StatusProps {
  workspace?: Partial<Workspace>
  transitionLabel?: string | null
  autoStopLabel?: string | null
  runnerOffline?: boolean
  hasActiveSession?: boolean
  canEdit?: boolean
}

function mountStatus({ workspace = {}, ...props }: StatusProps = {}) {
  return mount(WorkspaceChatStatus, {
    props: {
      workspace: buildWorkspace(workspace),
      transitionLabel: null,
      autoStopLabel: null,
      runnerOffline: false,
      hasActiveSession: false,
      canEdit: true,
      ...props,
    },
    global: { stubs },
  })
}

function disk(usedGib: number, freeGib: number): Workspace['disk_usage'] {
  return {
    used_bytes: usedGib * GIB,
    free_bytes: freeGib * GIB,
    total_bytes: (usedGib + freeGib) * GIB,
    observed_at: '2026-10-25T12:00:00Z',
  }
}

function trigger(wrapper: ReturnType<typeof mountStatus>) {
  return wrapper.get('[data-testid="workspace-chat-header-status-trigger"]')
}

function dot(wrapper: ReturnType<typeof mountStatus>): string[] {
  return trigger(wrapper).get('span.rounded-full').classes()
}

describe('WorkspaceChatStatus', () => {
  it('names the most important state first', () => {
    const offline = { runnerOffline: true, transitionLabel: 'Capturing', autoStopLabel: 'x' }
    expect(trigger(mountStatus(offline)).text()).toBe('Runner offline')
    const checking = { workspace: { intervention_required: true }, transitionLabel: 'Starting' }
    expect(trigger(mountStatus(checking)).text()).toBe('Checking state')
    expect(trigger(mountStatus({ transitionLabel: 'Starting…', autoStopLabel: 'x' })).text()).toBe(
      'Starting…',
    )
    expect(trigger(mountStatus({ autoStopLabel: 'Stops in 5 min' })).text()).toBe('Stops in 5 min')
    expect(trigger(mountStatus({ workspace: { status: 'stopped' } })).text()).toBe('stopped')
  })

  it('colours the dot by state and never green for an unusable workspace', () => {
    expect(dot(mountStatus())).toContain('bg-green-500')
    expect(dot(mountStatus({ hasActiveSession: true }))).toContain('bg-amber-500')
    expect(dot(mountStatus({ transitionLabel: 'Stopping…' }))).toContain('bg-amber-500')
    expect(dot(mountStatus({ workspace: { intervention_required: true } }))).toContain(
      'bg-amber-500',
    )
    expect(dot(mountStatus({ workspace: { status: 'failed' } }))).toContain('bg-destructive')
    expect(dot(mountStatus({ workspace: { status: 'delete_failed' } }))).toContain('bg-destructive')
    expect(dot(mountStatus({ workspace: { status: 'stopped' } }))).toContain(
      'bg-muted-foreground/40',
    )
    expect(dot(mountStatus({ runnerOffline: true, hasActiveSession: true }))).toContain(
      'bg-muted-foreground/40',
    )
  })

  it('surfaces an almost full disk next to the status, escalating when full', async () => {
    expect(mountStatus({ workspace: { disk_usage: disk(10, 10) } }).text()).not.toContain('Disk')
    const wrapper = mountStatus({ workspace: { disk_usage: disk(18.6, 1.4) } })
    const alert = wrapper.get('[data-testid="workspace-chat-header-disk-alert"]')
    expect(alert.text()).toBe('Disk 93% full')
    expect(alert.classes()).toContain('text-amber-600')

    await wrapper.setProps({ workspace: buildWorkspace({ disk_usage: disk(99, 1) }) })
    expect(wrapper.get('[data-testid="workspace-chat-header-disk-alert"]').classes()).toContain(
      'text-destructive',
    )
  })

  it('closes the panel and asks for more disk only for editors', async () => {
    const editor = mountStatus()
    editor.findComponent(stubs.Popover).vm.$emit('update:open', true)
    await editor.vm.$nextTick()
    expect(editor.get('[data-open]').attributes('data-open')).toBe('true')
    await editor.get('[data-testid="panel-increase-disk"]').trigger('click')
    expect(editor.emitted('increase-disk')).toHaveLength(1)
    expect(editor.get('[data-open]').attributes('data-open')).toBe('false')

    const member = mountStatus({ canEdit: false })
    await member.get('[data-testid="panel-increase-disk"]').trigger('click')
    expect(member.emitted('increase-disk')).toBeUndefined()
  })
})

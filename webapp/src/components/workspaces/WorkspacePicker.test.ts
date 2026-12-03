import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import WorkspacePicker from './WorkspacePicker.vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import { present } from '@/components/queries.fixtures'

const workspaceStore = {
  isWorkspaceTransitioning(id: string): boolean {
    return Boolean(this.workspaces.find((w) => w.id === id)?.active_operation)
  },
  canUseWorkspace(id: string): boolean {
    const w = this.workspaces.find((w) => w.id === id)
    return Boolean(w?.status === 'running' && w.runner_online && !this.isWorkspaceTransitioning(id))
  },
  workspaces: [] as Workspace[],
  fetchWorkspaces: vi.fn(),
  getWorkspaceTransitionLabel: vi.fn().mockReturnValue('Starting…'),
}

vi.mock('@/stores/workspaces', () => ({
  useWorkspaceStore: () => workspaceStore,
}))

function mountPicker(props: Record<string, unknown> = {}) {
  setActivePinia(createPinia())
  return mount(WorkspacePicker, {
    props: { modelValue: null, ...props },
    global: {
      stubs: {
        CreateWorkspaceDialog: { template: '<div />' },
        ...dropdownMenuStubs,
        DropdownMenuItem: { template: '<button @click="$emit(\'click\')"><slot /></button>' },
        DropdownMenuSeparator: true,
        Input: { template: '<input />' },
      },
    },
  })
}

function runningWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return buildWorkspace({
    id: 'ws-1',
    name: 'Alpha',
    qemu_disk_size_gb: 50,
    last_activity_at: '2026-03-29T10:00:00.000Z',
    created_at: '2026-03-29T10:00:00.000Z',
    updated_at: '2026-03-29T10:00:00.000Z',
    ...overrides,
  })
}

describe('WorkspacePicker', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('emits update:modelValue when an option is clicked', async () => {
    workspaceStore.workspaces = [runningWorkspace(), runningWorkspace({ id: 'ws-2', name: 'Beta' })]
    const wrapper = mountPicker({ modelValue: 'ws-1' })

    const option = wrapper
      .findAll('[data-testid="workspace-picker-option"]')
      .find((item) => item.text().includes('Beta'))
    expect(option).toBeTruthy()
    await present(option).trigger('click')

    expect(wrapper.emitted('update:modelValue')).toEqual([['ws-2']])
  })

  it('shows an amber dot and Busy label for a workspace with an active session', () => {
    workspaceStore.workspaces = [runningWorkspace({ has_active_session: true })]
    const wrapper = mountPicker({ modelValue: 'ws-1' })

    const trigger = wrapper.get('[data-testid="workspace-picker-trigger"]')
    const triggerDot = trigger.find('span[aria-hidden="true"]')
    expect(triggerDot.classes()).toContain('bg-amber-500')
    expect(wrapper.text()).toContain('Busy')
  })
})

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import type { Runner } from '@opencuria/client/types/runners'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'
import { dialogStubs, dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import RunnerAdminActions from './RunnerAdminActions.vue'

const runnerStore = vi.hoisted(() => ({
  rotateRunnerToken: vi.fn(),
  deleteRunner: vi.fn(),
  setRunnerInstance: vi.fn(),
}))
const auth = vi.hoisted(() => ({ isAdmin: true, isInstanceAdmin: false }))
vi.mock('@/stores/runners', () => ({ useRunnerStore: () => runnerStore }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/services/config', () => ({
  getConfig: () => ({ apiBaseUrl: '/api/v1', wsBaseUrl: 'https://cp.example.com' }),
}))

const runner = buildRunner({ id: 'runner-1', name: 'probe' })
const stubs = {
  ...dialogStubs,
  ...dropdownMenuStubs,
  Dialog: { props: ['open'], template: '<div v-if="open"><slot /></div>' },
  DropdownMenuItem: {
    emits: ['select'],
    template: '<button @click="$emit(\'select\')"><slot /></button>',
  },
}

function mountActions(shown: Runner = runner) {
  return mount(RunnerAdminActions, { props: { runner: shown }, global: { stubs } })
}

describe('RunnerAdminActions', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    auth.isInstanceAdmin = false
  })

  it('rotates the token only after confirmation and shows the new one once', async () => {
    runnerStore.rotateRunnerToken.mockResolvedValue({
      id: 'runner-1',
      name: 'probe',
      api_token: 'fresh-token',
      control_plane_version: 'v1.0.0',
    })
    const wrapper = mountActions()

    await wrapper.get('[data-testid="rotate-runner-token"]').trigger('click')
    expect(runnerStore.rotateRunnerToken).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="confirm-rotate-token"]').trigger('click')
    await flushPromises()

    expect(runnerStore.rotateRunnerToken).toHaveBeenCalledWith('runner-1')
    const command = wrapper
      .findAllComponents({ name: 'CopyButton' })
      .find((button) => button.props('label') === 'install command')
    expect(command?.props('text')).toContain('--token fresh-token --version v1.0.0')
  })

  it('leaves the detail view only when the runner was deleted', async () => {
    runnerStore.deleteRunner.mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    const wrapper = mountActions()

    await wrapper.get('[data-testid="delete-runner"]').trigger('click')
    await wrapper.get('[data-testid="confirm-delete-runner"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('deleted')).toBeUndefined()
    expect(wrapper.find('[data-testid="confirm-delete-runner"]').exists()).toBe(true)

    await wrapper.get('[data-testid="confirm-delete-runner"]').trigger('click')
    await flushPromises()
    expect(runnerStore.deleteRunner).toHaveBeenCalledWith('runner-1')
    expect(wrapper.emitted('deleted')).toEqual([[]])
  })

  it('offers organization admins no move between the organization and the instance', () => {
    expect(mountActions().find('[data-testid="move-runner"]').exists()).toBe(false)
  })

  it('shares a runner with all organizations once an instance admin confirms', async () => {
    auth.isInstanceAdmin = true
    runnerStore.setRunnerInstance.mockResolvedValue(true)
    const wrapper = mountActions()

    await wrapper.get('[data-testid="move-runner"]').trigger('click')
    expect(wrapper.text()).toContain('Share with all organizations?')
    expect(runnerStore.setRunnerInstance).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="confirm-move-runner"]').trigger('click')
    await flushPromises()

    expect(runnerStore.setRunnerInstance).toHaveBeenCalledWith('runner-1', true)
    expect(wrapper.find('[data-testid="confirm-move-runner"]').exists()).toBe(false)
  })

  it('keeps the confirmation open when the server refuses the move', async () => {
    auth.isInstanceAdmin = true
    runnerStore.setRunnerInstance.mockResolvedValue(false)
    const wrapper = mountActions(buildRunner({ id: 'runner-1', organization_id: null }))

    await wrapper.get('[data-testid="move-runner"]').trigger('click')
    expect(wrapper.text()).toContain('Move to this organization?')
    await wrapper.get('[data-testid="confirm-move-runner"]').trigger('click')
    await flushPromises()

    expect(runnerStore.setRunnerInstance).toHaveBeenCalledWith('runner-1', false)
    expect(wrapper.find('[data-testid="confirm-move-runner"]').exists()).toBe(true)
  })
})

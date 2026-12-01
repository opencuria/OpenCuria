import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import type { Runner } from '@opencuria/client/types/runners'
import { dialogStubs, dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import RunnerAdminActions from './RunnerAdminActions.vue'

const runnerStore = vi.hoisted(() => ({ rotateRunnerToken: vi.fn(), deleteRunner: vi.fn() }))
vi.mock('@/stores/runners', () => ({ useRunnerStore: () => runnerStore }))
vi.mock('@/services/config', () => ({
  getConfig: () => ({ apiBaseUrl: '/api/v1', wsBaseUrl: 'https://cp.example.com' }),
}))

const runner = { id: 'runner-1', name: 'probe' } as Runner
const stubs = {
  ...dialogStubs,
  ...dropdownMenuStubs,
  Dialog: { props: ['open'], template: '<div v-if="open"><slot /></div>' },
  DropdownMenuItem: {
    emits: ['select'],
    template: '<button @click="$emit(\'select\')"><slot /></button>',
  },
}

function mountActions() {
  return mount(RunnerAdminActions, { props: { runner }, global: { stubs } })
}

describe('RunnerAdminActions', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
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
})

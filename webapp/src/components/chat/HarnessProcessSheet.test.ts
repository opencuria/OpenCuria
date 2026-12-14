import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ref } from 'vue'

import HarnessProcessSheet from './HarnessProcessSheet.vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { usePreviewsStore } from '@/stores/previews'
import { useProcessesStore } from '@/stores/processes'
import { useSidePanelStore } from '@/stores/sidePanel'
import { makeProcess } from '@/stores/processes.fixtures'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import * as workspacesApi from '@/services/workspaces.api'

vi.mock('vue-sonner', async () => (await import('@/stores/processes.fixtures')).sonnerModule)

vi.mock('@/services/workspaces.api', async () =>
  (await import('@/stores/processes.fixtures')).workspacesApiModule(),
)

function mountSheet() {
  return mount(HarnessProcessSheet, {
    global: {
      provide: {
        [harnessWorkspaceIdKey as symbol]: ref('workspace-1'),
      },
      stubs: dialogStubs,
    },
  })
}

describe('HarnessProcessSheet', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('renders name, command, status, log path, and stop without force', () => {
    const store = useProcessesStore()
    store.processesByWorkspace['workspace-1'] = [makeProcess()]
    const wrapper = mountSheet()

    expect(wrapper.text()).toContain('dev-server')
    expect(wrapper.find('[data-testid="composer-process-command"]').text()).toBe('npm run dev')
    expect(wrapper.text()).toContain('running')
    expect(wrapper.find('[data-testid="composer-process-log-path"]').text()).toBe(
      '.opencuria/processes/process-1.log',
    )
    expect(wrapper.find('[data-testid="composer-process-stop"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('Force')
  })

  it('opens the web app of a process with a preview next to the chat', async () => {
    const store = useProcessesStore()
    store.processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'web', preview_url: 'https://k3x7.preview.test/' }),
      makeProcess({ id: 'process-2', name: 'worker' }),
      makeProcess({ id: 'process-3', name: 'tmp', kind: 'temp', preview_url: 'https://x/' }),
    ]
    const wrapper = mountSheet()
    const buttons = wrapper.findAll('[data-testid="composer-process-preview"]')
    expect(buttons).toHaveLength(1)
    await buttons[0]?.trigger('click')
    expect(usePreviewsStore().selected['workspace-1']).toBe('web')
    expect(useSidePanelStore().activeTab).toBe('preview')
    expect(useSidePanelStore().isOpen).toBe(true)
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('shows Not started and only start/delete for imported process definitions', () => {
    const store = useProcessesStore()
    store.processesByWorkspace['workspace-1'] = [
      makeProcess({ status: 'exited', run_count: 0, pid: null, log_path: '' }),
    ]
    const wrapper = mountSheet()
    expect(wrapper.text()).toContain('Not started')
    expect(wrapper.text()).not.toContain('exited')
    expect(wrapper.find('[data-testid="composer-process-stop"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="composer-process-start"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-process-restart"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="composer-process-delete"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-process-log-path"]').exists()).toBe(false)
  })

  it('shows restart + stop + delete and hides start for running processes', () => {
    const store = useProcessesStore()
    store.processesByWorkspace['workspace-1'] = [makeProcess({ status: 'running' })]
    const wrapper = mountSheet()
    expect(wrapper.find('[data-testid="composer-process-start"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="composer-process-stop"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-process-restart"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-process-delete"]').exists()).toBe(true)
  })

  it('marks temp processes and allows only stop for them', () => {
    const store = useProcessesStore()
    store.processesByWorkspace['workspace-1'] = [makeProcess({ kind: 'temp', status: 'running' })]
    const wrapper = mountSheet()
    expect(wrapper.find('[data-testid="composer-process-temp"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-process-stop"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="composer-process-start"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="composer-process-restart"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="composer-process-delete"]').exists()).toBe(false)
  })

  it('starts a not-yet-run process via the restart endpoint', async () => {
    const store = useProcessesStore()
    store.processesByWorkspace['workspace-1'] = [
      makeProcess({ status: 'exited', run_count: 0, pid: null, log_path: '' }),
    ]
    vi.mocked(workspacesApi.restartProcess).mockResolvedValue(
      makeProcess({ status: 'running', run_count: 1 }),
    )
    const wrapper = mountSheet()
    await wrapper.find('[data-testid="composer-process-start"]').trigger('click')
    await flushPromises()
    expect(workspacesApi.restartProcess).toHaveBeenCalledWith('workspace-1', 'process-1')
  })

  it('deletes only after the confirmation dialog', async () => {
    const store = useProcessesStore()
    store.processesByWorkspace['workspace-1'] = [makeProcess()]
    vi.mocked(workspacesApi.deleteProcess).mockResolvedValue(undefined)
    const wrapper = mountSheet()
    await wrapper.find('[data-testid="composer-process-delete"]').trigger('click')
    expect(wrapper.get('[data-testid="composer-process-delete-dialog"]').text()).toContain(
      "Delete process 'dev-server' from the list?",
    )
    expect(workspacesApi.deleteProcess).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="composer-process-delete-confirm"]').trigger('click')
    await flushPromises()
    expect(workspacesApi.deleteProcess).toHaveBeenCalledWith('workspace-1', 'process-1')
  })
})

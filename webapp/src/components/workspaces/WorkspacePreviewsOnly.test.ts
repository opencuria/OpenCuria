import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import type { WorkspaceProcess } from '@opencuria/client/types/workspaces'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import { makeProcess } from '@/stores/processes.fixtures'
import WorkspacePreviewsOnly from './WorkspacePreviewsOnly.vue'

const byWorkspace: Record<string, WorkspaceProcess[]> = {}
const processes = reactive({
  byWorkspace,
  loading: false,
  fetchProcesses: vi.fn(() => Promise.resolve()),
  processesFor(workspaceId: string): WorkspaceProcess[] {
    return this.byWorkspace[workspaceId] ?? []
  },
  isLoading(): boolean {
    return this.loading
  },
})
vi.mock('@/stores/processes', () => ({ useProcessesStore: () => processes }))

const stubs = {
  SidebarTrigger: true,
  SidePanelPreview: {
    props: ['workspaceId'],
    template: '<div data-testid="preview">{{ workspaceId }}</div>',
  },
  LoadingSpinner: { template: '<span data-testid="spinner" />' },
}
const shared = buildWorkspace({
  id: 'ws-1',
  name: 'Team app',
  access: 'previews',
  owner_label: 'Ada',
})

function mountView(workspace = shared) {
  return mount(WorkspacePreviewsOnly, { props: { workspace }, global: { stubs } })
}

beforeEach(() => {
  vi.clearAllMocks()
  processes.byWorkspace = {}
  processes.loading = false
})

describe('WorkspacePreviewsOnly', () => {
  it('shows the previews of a workspace shared for previews and who shares it', async () => {
    processes.byWorkspace = {
      'ws-1': [
        makeProcess({ name: 'web', preview_url: 'https://k.preview.test/' }),
        makeProcess({ name: 'worker', preview_url: null }),
      ],
    }
    const wrapper = mountView()
    await flushPromises()
    expect(processes.fetchProcesses).toHaveBeenCalledWith('ws-1')
    expect(wrapper.text()).toContain('Team app')
    expect(wrapper.text()).toContain('Shared by Ada')
    expect(wrapper.get('[data-testid="preview"]').text()).toBe('ws-1')
  })

  it('waits for the previews, then says when there are none', async () => {
    processes.loading = true
    const wrapper = mountView()
    expect(wrapper.find('[data-testid="spinner"]').exists()).toBe(true)
    processes.loading = false
    await flushPromises()
    expect(wrapper.get('[data-testid="workspace-previews-only-empty"]').text()).toContain(
      'No previews yet',
    )
  })

  it('loads the previews of another workspace it switches to', async () => {
    const wrapper = mountView()
    await wrapper.setProps({ workspace: buildWorkspace({ ...shared, id: 'ws-2' }) })
    expect(processes.fetchProcesses).toHaveBeenLastCalledWith('ws-2')
  })
})

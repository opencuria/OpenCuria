import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

import { useWorkspaceStore } from '@/stores/workspaces'

import FileExplorerPanel from './FileExplorerPanel.vue'
import { explorer, file, resetExplorer } from './fileExplorer.fixtures'

vi.mock('@/stores/fileExplorer', async () => {
  const { explorer: store } = await import('./fileExplorer.fixtures')
  return { useFileExplorerStore: () => store }
})
const socket = vi.hoisted(() => ({ reconnected: (): void => undefined, stop: vi.fn() }))
vi.mock('@/services/socket', () => ({
  onReconnect: (callback: () => void) => {
    socket.reconnected = callback
    return socket.stop
  },
}))

const stubs = {
  ScrollArea: { template: '<div><slot /></div>' },
  FileUploadZone: {
    name: 'FileUploadZone',
    props: ['workspaceId', 'targetPath'],
    emits: ['uploaded'],
    template: '<div><slot /></div>',
  },
  FileContextMenu: {
    name: 'FileContextMenu',
    props: ['node', 'x', 'y'],
    emits: ['close', 'download', 'copy-path'],
    template: '<div data-testid="context-menu" />',
  },
}

function mountPanel(workspaceId = 'ws-1') {
  return mount(FileExplorerPanel, { props: { workspaceId }, global: { stubs } })
}

beforeEach(() => {
  resetExplorer()
  setActivePinia(createPinia())
  socket.stop.mockClear()
})

describe('FileExplorerPanel', () => {
  it('loads the workspace root once and again for another workspace', async () => {
    const wrapper = mountPanel()
    expect(explorer.fetchDirectory).toHaveBeenCalledWith('ws-1', '/workspace')
    await wrapper.setProps({ workspaceId: 'ws-2' })
    expect(explorer.reset).toHaveBeenCalledOnce()
    expect(explorer.fetchDirectory).toHaveBeenLastCalledWith('ws-2', '/workspace')

    resetExplorer()
    explorer.tree = [file('/workspace/a.ts')]
    mountPanel()
    expect(explorer.fetchDirectory).not.toHaveBeenCalled()
  })

  it('opens selected files and refreshes after uploads or on request', async () => {
    explorer.tree = [file('/workspace/a.ts')]
    const wrapper = mountPanel()
    await wrapper.get('.cursor-pointer').trigger('click')
    expect(explorer.selectFile).toHaveBeenCalledWith('/workspace/a.ts', 'ws-1')
    await wrapper.get('button[title="Refresh"]').trigger('click')
    wrapper.getComponent(stubs.FileUploadZone).vm.$emit('uploaded')
    expect(explorer.refreshAll).toHaveBeenCalledTimes(2)
    expect(wrapper.getComponent(stubs.FileUploadZone).props('targetPath')).toBe('/workspace')
  })

  it('says that the files could not be loaded instead of that there are none', async () => {
    const wrapper = mountPanel()
    expect(wrapper.text()).toContain('No files found')
    explorer.loadingPaths = new Set(['/workspace'])
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('Loading files')
    explorer.loadingPaths = new Set()
    explorer.loadFailed = true
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('Files could not be loaded.')
    await wrapper.get('[data-testid="files-retry"]').trigger('click')
    expect(explorer.refreshAll).toHaveBeenCalledExactlyOnceWith('ws-1')
  })

  it('lists again once the runner or the server is back', async () => {
    const workspaces = useWorkspaceStore()
    workspaces.workspaces = [buildWorkspace({ id: 'ws-1' })]
    const wrapper = mountPanel()
    workspaces.updateWorkspaceRunnerOnline('ws-1', false)
    await wrapper.vm.$nextTick()
    expect(explorer.refreshAll).not.toHaveBeenCalled()
    workspaces.updateWorkspaceRunnerOnline('ws-1', true)
    await wrapper.vm.$nextTick()
    expect(explorer.refreshAll).toHaveBeenCalledTimes(1)
    socket.reconnected()
    expect(explorer.refreshAll).toHaveBeenCalledTimes(2)
    wrapper.unmount()
    expect(socket.stop).toHaveBeenCalledOnce()
  })

  it('opens the context menu where the user clicked and downloads from it', async () => {
    explorer.tree = [file('/workspace/a.ts')]
    const wrapper = mountPanel()
    expect(wrapper.find('[data-testid="context-menu"]').exists()).toBe(false)
    await wrapper.get('.cursor-pointer').trigger('contextmenu', { clientX: 40, clientY: 90 })
    const menu = wrapper.getComponent(stubs.FileContextMenu)
    expect(menu.props()).toMatchObject({ x: 40, y: 90, node: { path: '/workspace/a.ts' } })
    menu.vm.$emit('download', '/workspace/a.ts')
    expect(explorer.downloadFile).toHaveBeenCalledWith('ws-1', '/workspace/a.ts')
    menu.vm.$emit('close')
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="context-menu"]').exists()).toBe(false)
  })
})

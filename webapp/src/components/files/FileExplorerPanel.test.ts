import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import FileExplorerPanel from './FileExplorerPanel.vue'
import { explorer, file, resetExplorer } from './fileExplorer.fixtures'

vi.mock('@/stores/fileExplorer', async () => {
  const { explorer: store } = await import('./fileExplorer.fixtures')
  return { useFileExplorerStore: () => store }
})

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

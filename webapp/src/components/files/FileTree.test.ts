import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { FileNode } from '@/types'

import FileTree from './FileTree.vue'
import { directory, file, resetExplorer } from './fileExplorer.fixtures'

vi.mock('@/stores/fileExplorer', async () => {
  const { explorer: store } = await import('./fileExplorer.fixtures')
  return { useFileExplorerStore: () => store }
})

beforeEach(() => {
  resetExplorer()
})

describe('FileTree', () => {
  it('says so when the folder is empty', () => {
    const wrapper = mount(FileTree, { props: { nodes: [], workspaceId: 'ws' } })
    expect(wrapper.text()).toBe('No files found')
  })

  it('lists the top-level nodes and forwards selection and context menus', async () => {
    const wrapper = mount(FileTree, {
      props: { nodes: [directory('/workspace/src'), file('/workspace/a.ts')], workspaceId: 'ws' },
    })
    expect(wrapper.text()).not.toContain('No files found')
    const rows = wrapper.findAll('.cursor-pointer')
    expect(rows.map((row) => row.text())).toEqual(['src', 'a.ts'])
    await rows[1]?.trigger('click')
    await rows[0]?.trigger('contextmenu')
    expect(wrapper.emitted('select')).toEqual([['/workspace/a.ts']])
    const [[event, node] = []] = wrapper.emitted<[MouseEvent, FileNode]>('contextmenu') ?? []
    expect(event).toBeInstanceOf(MouseEvent)
    expect(node?.path).toBe('/workspace/src')
  })
})

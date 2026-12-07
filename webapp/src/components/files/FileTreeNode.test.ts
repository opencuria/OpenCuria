import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { FileNode } from '@/types'

import FileTreeNode from './FileTreeNode.vue'
import { directory, explorer, file, resetExplorer } from './fileExplorer.fixtures'

vi.mock('@/stores/fileExplorer', async () => {
  const { explorer: store } = await import('./fileExplorer.fixtures')
  return { useFileExplorerStore: () => store }
})

function mountNode(node: FileNode, depth = 0) {
  return mount(FileTreeNode, { props: { node, depth, workspaceId: 'ws' } })
}

function row(wrapper: ReturnType<typeof mountNode>, name: string) {
  const found = wrapper
    .findAll('.cursor-pointer')
    .find((candidate) => candidate.text().startsWith(name))
  if (!found) throw new Error(`no row ${name}`)
  return found
}

beforeEach(() => {
  resetExplorer()
})

describe('FileTreeNode', () => {
  it('selects files and toggles folders', async () => {
    const tree = mountNode(directory('/workspace/src', [file('/workspace/src/a.ts')]))
    await row(tree, 'src').trigger('click')
    expect(explorer.toggleExpand).toHaveBeenCalledWith('/workspace/src', 'ws')
    expect(tree.emitted('select')).toBeUndefined()
    const leaf = mountNode(file('/workspace/a.ts'), 2)
    await row(leaf, 'a.ts').trigger('click')
    expect(leaf.emitted('select')).toEqual([['/workspace/a.ts']])
    expect((row(leaf, 'a.ts').element as HTMLElement).style.paddingLeft).toBe('32px')
  })

  it('shows the children of an expanded folder and passes their events up', async () => {
    const node = directory('/workspace/src', [file('/workspace/src/a.ts')])
    const wrapper = mountNode(node)
    expect(wrapper.text()).not.toContain('a.ts')
    explorer.expandedPaths = new Set(['/workspace/src'])
    await wrapper.vm.$nextTick()
    await row(wrapper, 'a.ts').trigger('click')
    await row(wrapper, 'a.ts').trigger('contextmenu')
    expect(wrapper.emitted('select')).toEqual([['/workspace/src/a.ts']])
    const [[, contextNode] = []] = wrapper.emitted<[MouseEvent, FileNode]>('contextmenu') ?? []
    expect(contextNode?.path).toBe('/workspace/src/a.ts')
  })

  it('shows loading for an expanded folder without children yet', () => {
    explorer.expandedPaths = new Set(['/workspace/src'])
    explorer.loadingPaths = new Set(['/workspace/src'])
    expect(mountNode(directory('/workspace/src')).text()).toContain('Loading...')
    explorer.loadingPaths = new Set()
    expect(mountNode(directory('/workspace/src')).text()).not.toContain('Loading...')
  })

  it('marks the selected file and shows human file sizes', () => {
    explorer.selectedPath = '/workspace/big.bin'
    const wrapper = mountNode(file('/workspace/big.bin', 1536))
    expect(row(wrapper, 'big.bin').classes()).toContain('bg-primary/10')
    expect(wrapper.text()).toContain('1.5 KB')
    expect(mountNode(file('/workspace/small', 512)).text()).toContain('512 B')
    expect(mountNode(file('/workspace/empty', 0)).text()).toBe('empty')
  })

  it('accepts drops on folders only', () => {
    const folder = mountNode(directory('/workspace/src'))
    const over = new Event('dragover', { cancelable: true })
    row(folder, 'src').element.dispatchEvent(over)
    expect(over.defaultPrevented).toBe(true)
    const leaf = mountNode(file('/workspace/a.ts'))
    const ignored = new Event('dragover', { cancelable: true })
    row(leaf, 'a.ts').element.dispatchEvent(ignored)
    expect(ignored.defaultPrevented).toBe(false)
    const drop = new Event('drop', { cancelable: true, bubbles: true })
    row(leaf, 'a.ts').element.dispatchEvent(drop)
    expect(drop.defaultPrevented).toBe(false)
  })
})

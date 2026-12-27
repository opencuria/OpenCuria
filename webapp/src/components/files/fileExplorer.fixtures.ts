/** A reactive stand-in for the file explorer store the tree components read. */
import { reactive } from 'vue'
import { vi } from 'vitest'
import type { FileNode } from '@/types'

export const explorer = reactive({
  tree: [] as FileNode[],
  expandedPaths: new Set<string>(),
  loadingPaths: new Set<string>(),
  loadFailed: false,
  selectedPath: null as string | null,
  fetchDirectory: vi.fn(() => Promise.resolve()),
  toggleExpand: vi.fn(),
  selectFile: vi.fn(),
  refreshAll: vi.fn(),
  downloadFile: vi.fn(() => Promise.resolve()),
  reset: vi.fn(),
})

/** Empty tree, nothing expanded or selected, fresh spies. */
export function resetExplorer(): void {
  explorer.tree = []
  explorer.expandedPaths = new Set()
  explorer.loadingPaths = new Set()
  explorer.loadFailed = false
  explorer.selectedPath = null
  for (const spy of [
    explorer.fetchDirectory,
    explorer.toggleExpand,
    explorer.selectFile,
    explorer.refreshAll,
    explorer.downloadFile,
    explorer.reset,
  ])
    spy.mockClear()
}

export function file(path: string, size = 0): FileNode {
  return { name: path.split('/').pop() ?? path, path, type: 'file', size }
}

export function directory(path: string, children?: FileNode[]): FileNode {
  return {
    name: path.split('/').pop() ?? path,
    path,
    type: 'directory',
    size: 0,
    ...(children ? { children } : {}),
  }
}

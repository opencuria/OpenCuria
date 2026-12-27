/**
 * File explorer store — manages the file explorer panel state,
 * tree structure, uploads, and downloads. Files open in the editor store;
 * bytes move over signed HTTP links, never through the socket.
 */

import { defineStore } from 'pinia'
import { ref, type Ref } from 'vue'
import type { FileNode } from '@/types'
import type { FileEntry } from '@opencuria/client/types/workspaces'
import { canTransferFile, fileTransferLimitMessage } from '@opencuria/chat-core/workspaceFiles'
import type { WorkspaceFileUploadResult } from '@opencuria/client/files'
import { listWorkspaceFiles, findWorkspaceFiles } from '@/services/socket'
import { startDownload, workspaceFiles } from '@/services/workspaceFiles'
import { errorMessage } from '@opencuria/client/failures'
import { useWorkspaceStore } from './workspaces'
import { useNotificationStore } from '@/stores/notifications'
import { useSidePanelStore } from '@/stores/sidePanel'
import { useEditorStore } from '@/stores/editor'

interface WorkspaceUpload {
  directory: string
  filename: string
  body: Blob
  /** `replace` overwrites an existing file; `rename` keeps it as `name_1.ext`. */
  conflict: 'rename' | 'replace'
  /** Refresh the explorer directory afterwards (default true). */
  refreshExplorer?: boolean
  signal?: AbortSignal
}

function isAbort(error: unknown, signal?: AbortSignal): boolean {
  return signal?.aborted === true || (error instanceof Error && error.name === 'AbortError')
}

const ROOT = '/workspace'

/** Nodes of a listing; a directory listed again keeps what was loaded below it. */
function toNodes(entries: FileEntry[], previous: FileNode[] = []): FileNode[] {
  const known = new Map(previous.map((node) => [node.path, node.children]))
  return entries.map((e) => {
    const children = e.type === 'directory' ? known.get(e.path) : undefined
    return {
      name: e.name,
      path: e.path,
      type: e.type,
      size: e.size,
      isExpanded: false,
      ...(children ? { children } : {}),
    }
  })
}

function findNode(nodes: FileNode[], targetPath: string): FileNode | null {
  for (const node of nodes) {
    if (node.path === targetPath) return node
    const child = node.children ? findNode(node.children, targetPath) : null
    if (child) return child
  }
  return null
}

/** The directories between the root and `path`, outermost first (neither included). */
function ancestorDirectories(path: string): string[] {
  const segments = path.split('/').filter(Boolean).slice(1, -1)
  return segments.map((_segment, index) => `${ROOT}/${segments.slice(0, index + 1).join('/')}`)
}

/** The workspace root itself or any path below it (not checked for `..` parts). */
function isWithinWorkspaceRoot(path: string): boolean {
  return path === ROOT || path.startsWith(`${ROOT}/`)
}

/** Abort controllers of the explorer's requests, so a reset cancels them all. */
type Controllers = Set<AbortController>

async function withController<T>(
  controllers: Controllers,
  run: (controller: AbortController) => Promise<T>,
): Promise<T> {
  const controller = new AbortController()
  controllers.add(controller)
  try {
    return await run(controller)
  } finally {
    controllers.delete(controller)
  }
}

/** The tree, its expanded and loading directories, and directory listings over the socket. */
function createTree(controllers: Controllers) {
  const tree = ref<FileNode[]>([])
  const expandedPaths = ref<Set<string>>(new Set())
  const loadingPaths = ref<Set<string>>(new Set())
  /** The last listing of the root failed; an empty tree then says nothing. */
  const loadFailed = ref(false)

  function setTree(path: string, entries: FileEntry[]): void {
    const directory = findNode(tree.value, path)
    if (path === ROOT) tree.value = toNodes(entries, tree.value)
    else if (directory) directory.children = toNodes(entries, directory.children)
  }

  async function requestDirectory(
    workspaceId: string,
    path: string,
    updateTree: boolean,
    signal?: AbortSignal,
  ): Promise<FileEntry[] | null> {
    const loading = loadingPaths.value
    if (updateTree) loading.add(path)
    try {
      return await withController(controllers, async (controller) => {
        const requestSignal = signal
          ? AbortSignal.any([signal, controller.signal])
          : controller.signal
        const result = await listWorkspaceFiles(workspaceId, path, requestSignal)
        if (requestSignal.aborted) return null
        if (updateTree) setTree(path, result.entries)
        if (updateTree && path === ROOT) loadFailed.value = false
        return result.entries
      })
    } catch {
      if (updateTree && path === ROOT) loadFailed.value = true
      return null
    } finally {
      if (updateTree) loading.delete(path)
    }
  }

  /** Load a directory into the tree; failures leave it as it was (never rejects). */
  function fetchDirectory(workspaceId: string, path: string): Promise<void> {
    return requestDirectory(workspaceId, path, true).then(() => undefined)
  }

  /** Fetch a directory listing without changing the shared explorer tree. */
  function fetchDirectoryEntries(
    workspaceId: string,
    path: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<FileEntry[] | null> {
    return requestDirectory(workspaceId, path, false, options.signal)
  }

  async function ensureDirectoryLoaded(workspaceId: string, path: string): Promise<void> {
    if (path !== ROOT) {
      const node = findNode(tree.value, path)
      if (node?.type !== 'directory' || node.children) return
    }
    await fetchDirectory(workspaceId, path)
  }

  function toggleExpand(path: string, workspaceId: string): void {
    if (expandedPaths.value.has(path)) {
      expandedPaths.value.delete(path)
    } else {
      expandedPaths.value.add(path)
      // Fetch children if not loaded
      void fetchDirectory(workspaceId, path)
    }
  }

  function refreshAll(workspaceId: string): void {
    void fetchDirectory(workspaceId, ROOT)
    for (const path of expandedPaths.value) void fetchDirectory(workspaceId, path)
  }

  return {
    tree,
    expandedPaths,
    loadingPaths,
    loadFailed,
    setTree,
    fetchDirectory,
    fetchDirectoryEntries,
    ensureDirectoryLoaded,
    toggleExpand,
    refreshAll,
  }
}

type Tree = ReturnType<typeof createTree>

/** Selecting and opening paths: directories expand, files open in the editor. */
function createNavigation(tree: Tree) {
  const selectedPath = ref<string | null>(null)

  function selectFile(path: string, workspaceId: string): void {
    selectedPath.value = path
    void useEditorStore().openFile(workspaceId, path)
  }

  /** Open an already-resolved filesystem path (not a URL). */
  async function openPath(
    workspaceId: string,
    path: string,
    options: { revealInExplorer?: boolean } = {},
  ): Promise<void> {
    if (!isWithinWorkspaceRoot(path)) return
    if (options.revealInExplorer ?? true) useSidePanelStore().open('files')
    await tree.ensureDirectoryLoaded(workspaceId, ROOT)
    for (const directory of ancestorDirectories(path)) {
      tree.expandedPaths.value.add(directory)
      await tree.ensureDirectoryLoaded(workspaceId, directory)
    }
    if (findNode(tree.tree.value, path)?.type !== 'directory') {
      selectFile(path, workspaceId)
      return
    }
    tree.expandedPaths.value.add(path)
    selectedPath.value = path
    await tree.ensureDirectoryLoaded(workspaceId, path)
  }

  return { selectedPath, selectFile, openPath }
}

/** Searches, downloads over signed links and uploads. */
function createTransfers(controllers: Controllers, tree: Tree) {
  async function findFiles(workspaceId: string, query: string, limit = 50): Promise<string[]> {
    try {
      return await withController(controllers, async (controller) => {
        const result = await findWorkspaceFiles(workspaceId, query, limit, controller.signal)
        return controller.signal.aborted ? [] : result.paths
      })
    } catch {
      return []
    }
  }

  /** Save a file, or a folder as `.tar.gz`, straight from its signed link. */
  async function downloadFile(workspaceId: string, path: string): Promise<void> {
    if (useWorkspaceStore().isWorkspaceTransitioning(workspaceId)) return
    await withController(controllers, async (controller) => {
      try {
        const link = await workspaceFiles().link(workspaceId, path, controller.signal)
        if (controller.signal.aborted) return
        if (!canTransferFile(link.size)) throw new Error(fileTransferLimitMessage())
        startDownload(link.downloadUrl)
      } catch (error) {
        if (!controller.signal.aborted) {
          useNotificationStore().error(
            'Download failed',
            errorMessage(error, 'Download failed. Please retry.'),
          )
        }
      }
    })
  }

  /**
   * Upload one file and refresh its explorer directory. Failures are shown
   * as a toast and resolve to `null`; cancelled uploads stay silent.
   */
  async function uploadFile(
    workspaceId: string,
    upload: WorkspaceUpload,
  ): Promise<WorkspaceFileUploadResult | null> {
    const { refreshExplorer = true, ...input } = upload
    try {
      const result = await workspaceFiles().upload(workspaceId, input)
      if (refreshExplorer) void tree.fetchDirectory(workspaceId, input.directory)
      return result
    } catch (error) {
      if (!isAbort(error, input.signal)) {
        const message = errorMessage(error, '')
        useNotificationStore().error('Upload failed', message || 'The file could not be uploaded.')
      }
      return null
    }
  }

  return { findFiles, downloadFile, uploadFile }
}

function resetExplorer(
  controllers: Controllers,
  tree: Tree,
  selectedPath: Ref<string | null>,
): void {
  for (const controller of controllers) controller.abort()
  controllers.clear()
  selectedPath.value = null
  tree.tree.value = []
  tree.expandedPaths.value = new Set()
  tree.loadingPaths.value = new Set()
  tree.loadFailed.value = false
}

export const useFileExplorerStore = defineStore('fileExplorer', () => {
  const controllers: Controllers = new Set()
  const tree = createTree(controllers)
  const navigation = createNavigation(tree)
  return {
    // state
    tree: tree.tree,
    expandedPaths: tree.expandedPaths,
    selectedPath: navigation.selectedPath,
    loadingPaths: tree.loadingPaths,
    loadFailed: tree.loadFailed,
    // actions
    setTree: tree.setTree,
    toggleExpand: tree.toggleExpand,
    selectFile: navigation.selectFile,
    openPath: navigation.openPath,
    reset: () => {
      resetExplorer(controllers, tree, navigation.selectedPath)
    },
    fetchDirectory: tree.fetchDirectory,
    fetchDirectoryEntries: tree.fetchDirectoryEntries,
    refreshAll: tree.refreshAll,
    ...createTransfers(controllers, tree),
  }
})

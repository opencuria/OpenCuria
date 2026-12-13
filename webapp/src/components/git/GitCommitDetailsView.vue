<script setup lang="ts">
/**
 * GitCommitDetailsView — inline commit details below an expanded graph row.
 *
 * Stacked layout: summary (subject, meta, stats) on top, file list below.
 * Clicking a file selects it for diff in the main area. Height is resizable
 * and persisted through the store (cdvHeight).
 */
import { computed, ref } from 'vue'
import type { GitCommitFile } from '@opencuria/chat-core/gitTypes'
import { usePointerDrag } from '@/composables/usePointerDrag'
import { useGitStore } from '@/stores/git'
import { formatDate } from '@/lib/utils'
import { STORED, readStored, writeStored } from '@/lib/browserStorage'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { ChevronDown, ChevronRight, FolderTree, List, X } from '@lucide/vue'
import WorkspaceFileIcon from '@/components/files/WorkspaceFileIcon.vue'
import CopyButton from '@/components/common/CopyButton.vue'
import GitCommitFileRow from './GitCommitFileRow.vue'

const props = defineProps<{
  hash: string
}>()

const store = useGitStore()

const details = computed(() =>
  store.expandedCommitHash === props.hash ? store.expandedCommitDetails : null,
)
const commit = computed(() => store.currentRepo?.commits.find((c) => c.hash === props.hash) ?? null)
/** Commit row may be paged out (outside the initial 200 history window), so
 * fall back to the lazily loaded details subject when the snapshot row is
 * missing. */
const subject = computed(() => commit.value?.message ?? details.value?.message ?? '')
const isLoading = computed(() => store.isCommitDetailsLoading(props.hash))
const loadError = computed(() => store.commitDetailsErrorFor(props.hash))
const isFetching = computed(
  () => isLoading.value || (details.value === null && loadError.value === null),
)
const files = computed<GitCommitFile[]>(() => details.value?.fileChanges ?? [])

const totalAdditions = computed(() => files.value.reduce((sum, f) => sum + f.additions, 0))
const totalDeletions = computed(() => files.value.reduce((sum, f) => sum + f.deletions, 0))

// --- File view type (tree / list, persisted locally) ---

function loadViewType(): 'tree' | 'list' {
  try {
    return readStored(STORED.commitFilesView) === 'list' ? 'list' : 'tree'
  } catch {
    return 'tree'
  }
}
const viewType = ref<'tree' | 'list'>(loadViewType())
function setViewType(v: 'tree' | 'list'): void {
  viewType.value = v
  try {
    writeStored(STORED.commitFilesView, v)
  } catch {
    // Non-fatal.
  }
}

// --- File tree (compacted folders, collapsible) ---

interface TreeFolderNode {
  kind: 'folder'
  name: string
  fullPath: string
  children: TreeNode[]
}
interface TreeFileNode {
  kind: 'file'
  name: string
  fullPath: string
  file: GitCommitFile
}
type TreeNode = TreeFolderNode | TreeFileNode

interface FlatRow {
  kind: 'folder' | 'file'
  name: string
  fullPath: string
  depth: number
  open: boolean
  file: GitCommitFile | null
}

function buildTree(commitFiles: GitCommitFile[]): TreeFolderNode {
  const root: TreeFolderNode = { kind: 'folder', name: '', fullPath: '', children: [] }
  for (const file of commitFiles) {
    const parts = file.newPath.split('/').filter((p) => p.length > 0)
    const name = parts.pop()
    if (name === undefined) continue
    let parent = root
    for (const part of parts) parent = childFolder(parent, part)
    const fullPath = parent.fullPath ? `${parent.fullPath}/${name}` : name
    parent.children.push({ kind: 'file', name, fullPath, file })
  }
  return root
}

/** The child folder `name` of `parent`, created on first use. */
function childFolder(parent: TreeFolderNode, name: string): TreeFolderNode {
  const existing = parent.children.find(
    (c): c is TreeFolderNode => c.kind === 'folder' && c.name === name,
  )
  if (existing) return existing
  const fullPath = parent.fullPath ? `${parent.fullPath}/${name}` : name
  const folder: TreeFolderNode = { kind: 'folder', name, fullPath, children: [] }
  parent.children.push(folder)
  return folder
}

/** The only child of `folder` when that child is a folder. */
function soleFolderChild(folder: TreeFolderNode): TreeFolderNode | null {
  const [child, ...others] = folder.children
  return child?.kind === 'folder' && others.length === 0 ? child : null
}

/** Merge folders with a single folder child (a/b compaction). */
function compactNodes(nodes: TreeNode[]): TreeNode[] {
  return nodes.map((node) => {
    if (node.kind !== 'folder') return node
    let current = node
    for (let child = soleFolderChild(current); child; child = soleFolderChild(current)) {
      current = {
        kind: 'folder',
        name: `${current.name}/${child.name}`,
        fullPath: child.fullPath,
        children: child.children,
      }
    }
    return { ...current, children: compactNodes(current.children) }
  })
}

function sortNodes(nodes: TreeNode[]): TreeNode[] {
  return [...nodes]
    .sort((a, b) => {
      if (a.kind !== b.kind) return a.kind === 'folder' ? -1 : 1
      return a.name.localeCompare(b.name)
    })
    .map((node) =>
      node.kind === 'folder' ? { ...node, children: sortNodes(node.children) } : node,
    )
}

/** Full paths of collapsed folders. */
const closedFolders = ref<Set<string>>(new Set())

function toggleFolder(fullPath: string): void {
  const next = new Set(closedFolders.value)
  if (next.has(fullPath)) {
    next.delete(fullPath)
  } else {
    next.add(fullPath)
  }
  closedFolders.value = next
}

const treeRows = computed<FlatRow[]>(() => {
  const rows: FlatRow[] = []
  const walk = (nodes: TreeNode[], depth: number): void => {
    for (const node of nodes) {
      if (node.kind === 'folder') {
        const open = !closedFolders.value.has(node.fullPath)
        rows.push({
          kind: 'folder',
          name: node.name,
          fullPath: node.fullPath,
          depth,
          open,
          file: null,
        })
        if (open) walk(node.children, depth + 1)
      } else {
        rows.push({
          kind: 'file',
          name: node.name,
          fullPath: node.fullPath,
          depth,
          open: true,
          file: node.file,
        })
      }
    }
  }
  walk(sortNodes(compactNodes(buildTree(files.value).children)), 0)
  return rows
})

const listRows = computed<GitCommitFile[]>(() =>
  [...files.value].sort((a, b) => a.newPath.localeCompare(b.newPath)),
)

function retryDetails(): void {
  // `toggleCommitDetails` collapses when the hash is already expanded;
  // re-expand explicitly so a retry always re-fetches.
  store.closeCommitDetails()
  void store.toggleCommitDetails(props.hash)
}

function openParent(hash: string): void {
  store.closeCommitDetails()
  void store.toggleCommitDetails(hash)
}

// --- Height resize (persisted via the store) ---

let resizeStartY = 0
let resizeStartHeight = 0

const {
  dragging: isResizing,
  onPointerDown: onResizeDown,
  onPointerMove: onResizeMove,
  onPointerUp: onResizeUp,
} = usePointerDrag({
  start: (event) => {
    resizeStartY = event.clientY
    resizeStartHeight = store.cdvHeight
  },
  move: (event) => {
    store.setCdvHeight(resizeStartHeight + (event.clientY - resizeStartY))
  },
})
</script>

<template>
  <div
    class="flex flex-col"
    :style="{ height: `${store.cdvHeight}px` }"
    data-testid="git-commit-details"
  >
    <div
      v-if="isLoading"
      class="px-1 py-2 text-[11px] text-muted-foreground"
      data-testid="git-commit-details-loading"
    >
      Loading commit details…
    </div>
    <div
      v-else-if="loadError"
      class="flex flex-col items-start gap-1.5 px-1 py-2"
      data-testid="git-commit-details-error"
    >
      <p class="text-[11px] text-error">{{ loadError }}</p>
      <Button
        variant="outline"
        size="sm"
        class="h-6 text-[11px]"
        data-testid="git-cdv-retry"
        @click="retryDetails"
      >
        Retry
      </Button>
    </div>
    <template v-else>
      <div
        class="min-h-0 max-h-[45%] shrink-0 overflow-auto border-b border-border p-2"
        data-testid="git-cdv-summary"
      >
        <div
          v-if="subject"
          class="text-xs font-medium text-foreground"
          data-testid="git-cdv-subject"
        >
          {{ subject }}
        </div>
        <dl
          class="mt-1.5 grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-0.5 text-[11px] leading-4"
        >
          <dt class="font-medium text-muted-foreground">Commit</dt>
          <dd class="flex min-w-0 items-center gap-1" data-testid="git-cdv-hash">
            <span class="min-w-0 truncate font-mono text-foreground" :title="details?.hash ?? hash">
              {{ details?.hash ?? hash }}
            </span>
            <CopyButton
              :text="details?.hash ?? hash"
              label="commit hash"
              size="icon-sm"
              class="h-5 w-5 shrink-0"
              data-testid="git-cdv-copy-hash"
            />
          </dd>
          <dt class="font-medium text-muted-foreground">Parents</dt>
          <dd class="min-w-0 truncate" data-testid="git-cdv-parents">
            <span v-if="(details?.parents ?? []).length === 0" class="text-muted-foreground">
              None
            </span>
            <template v-else>
              <button
                v-for="(parent, index) in details?.parents ?? []"
                :key="parent"
                type="button"
                class="cursor-pointer font-mono text-foreground hover:underline"
                :data-testid="`git-cdv-parent-${parent}`"
                :title="`Show commit ${parent}`"
                @click="openParent(parent)"
              >
                {{ parent.slice(0, 7)
                }}<span v-if="index < (details?.parents.length ?? 0) - 1">, </span>
              </button>
            </template>
          </dd>
          <dt class="font-medium text-muted-foreground">Author</dt>
          <dd
            class="min-w-0 truncate text-foreground"
            :title="details ? `${details.author} <${details.authorEmail}>` : ''"
          >
            {{ details?.author }}
            <span v-if="details?.authorEmail" class="text-muted-foreground">
              &lt;{{ details.authorEmail }}&gt;
            </span>
          </dd>
          <dt class="font-medium text-muted-foreground">Date</dt>
          <dd class="min-w-0 truncate text-foreground" :title="details?.authorDate ?? ''">
            {{ details ? formatDate(details.authorDate) : '' }}
          </dd>
          <template v-if="details && details.committerDate !== details.authorDate">
            <dt class="font-medium text-muted-foreground">Committer</dt>
            <dd class="min-w-0 truncate text-foreground">
              {{ details.committer }}
              <span v-if="details.committerEmail" class="text-muted-foreground">
                &lt;{{ details.committerEmail }}&gt;
              </span>
              · {{ formatDate(details.committerDate) }}
            </dd>
          </template>
        </dl>
        <p
          v-if="details?.body"
          class="mt-1.5 whitespace-pre-wrap text-[11px] text-muted-foreground"
          data-testid="git-cdv-body"
        >
          {{ details.body }}
        </p>
        <p class="mt-1.5 text-[11px] text-muted-foreground">
          <span class="text-success">+{{ totalAdditions }}</span>
          {{ ' ' }}
          <span class="text-error">−{{ totalDeletions }}</span>
          {{ ' ' }}· {{ files.length }} file{{ files.length === 1 ? '' : 's' }}
        </p>
      </div>

      <div class="flex min-h-0 flex-1 flex-col" data-testid="git-cdv-files">
        <div class="flex shrink-0 items-center gap-1 px-2 py-1">
          <span class="truncate text-[11px] font-medium text-foreground">
            Files ({{ files.length }})
          </span>
          <span class="flex-1" />
          <Button
            variant="ghost"
            size="icon-sm"
            class="h-5 w-5"
            :class="{ 'bg-muted': viewType === 'tree' }"
            title="File tree view"
            data-testid="git-cdv-view-tree"
            @click="setViewType('tree')"
          >
            <FolderTree :size="12" />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            class="h-5 w-5"
            :class="{ 'bg-muted': viewType === 'list' }"
            title="File list view"
            data-testid="git-cdv-view-list"
            @click="setViewType('list')"
          >
            <List :size="12" />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            class="h-5 w-5"
            title="Close commit details"
            data-testid="git-cdv-close"
            @click="store.closeCommitDetails()"
          >
            <X :size="12" />
          </Button>
        </div>
        <ScrollArea class="min-h-0 flex-1">
          <div
            v-if="isFetching"
            class="px-2 py-1 text-[11px] text-muted-foreground"
            data-testid="git-cdv-files-loading"
          >
            Loading files…
          </div>
          <div v-else-if="files.length === 0" class="px-2 py-1 text-[11px] text-muted-foreground">
            No files changed in this commit.
          </div>
          <div v-else-if="viewType === 'tree'" class="p-1">
            <div v-for="row in treeRows" :key="`${row.kind}-${row.fullPath}`">
              <div
                v-if="row.kind === 'folder'"
                class="flex cursor-pointer items-center gap-1 rounded-md px-1.5 py-1 hover:bg-muted"
                :style="{ paddingLeft: `${6 + row.depth * 14}px` }"
                :data-testid="`git-cdv-folder-${row.fullPath}`"
                @click="toggleFolder(row.fullPath)"
              >
                <component
                  :is="row.open ? ChevronDown : ChevronRight"
                  :size="12"
                  class="shrink-0 text-muted-foreground"
                />
                <WorkspaceFileIcon
                  :path="row.fullPath"
                  :name="row.name"
                  :directory="true"
                  :expanded="row.open"
                  :size="14"
                />
                <span class="min-w-0 truncate text-xs text-foreground">{{ row.name }}</span>
              </div>
              <GitCommitFileRow v-else-if="row.file" :file="row.file" :depth="row.depth" />
            </div>
          </div>
          <div v-else class="p-1">
            <GitCommitFileRow v-for="file in listRows" :key="file.newPath" :file="file" />
          </div>
        </ScrollArea>
      </div>
    </template>

    <div
      role="separator"
      aria-orientation="horizontal"
      aria-label="Resize commit details"
      title="Drag to resize"
      class="group relative h-1.5 shrink-0 cursor-row-resize touch-none"
      :class="{ 'select-none': isResizing }"
      data-testid="git-cdv-resize"
      @pointerdown="onResizeDown"
      @pointermove="onResizeMove"
      @pointerup="onResizeUp"
      @pointercancel="onResizeUp"
    >
      <div
        class="absolute inset-x-0 top-1/2 h-px -translate-y-1/2 bg-border transition-colors group-hover:bg-primary"
        :class="{ 'bg-primary': isResizing }"
      />
    </div>
  </div>
</template>

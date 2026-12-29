<script setup lang="ts">
/**
 * FileExplorerPanel — file tree content for the side panel Files tab.
 *
 * Panel chrome (resize handle, close button) lives in WorkspaceSidePanel;
 * this component only renders the tree, upload zone and context menu.
 */
import { onMounted, onUnmounted, ref, watch } from 'vue'
import type { FileNode } from '@/types'
import { onReconnect } from '@/services/socket'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { useWorkspaceStore } from '@/stores/workspaces'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { RefreshCw } from '@lucide/vue'
import FileTree from './FileTree.vue'
import FileContextMenu from './FileContextMenu.vue'
import FileUploadZone from './FileUploadZone.vue'

const props = defineProps<{
  workspaceId: string
}>()

const store = useFileExplorerStore()
const workspaceStore = useWorkspaceStore()

// Context menu state
const contextMenu = ref<{
  x: number
  y: number
  node: FileNode
} | null>(null)

// Load root on first open
onMounted(() => {
  if (store.tree.length === 0) {
    void store.fetchDirectory(props.workspaceId, '/workspace')
  }
})

// Re-fetch when workspace changes
watch(
  () => props.workspaceId,
  () => {
    store.reset()
    void store.fetchDirectory(props.workspaceId, '/workspace')
  },
)

// Files may have changed, or never loaded, while the runner or the server was away.
watch(
  () => workspaceStore.canUseWorkspace(props.workspaceId),
  (usable) => {
    if (usable) handleRefresh()
  },
)
onUnmounted(onReconnect(handleRefresh))

function handleSelect(path: string): void {
  store.selectFile(path, props.workspaceId)
}

function handleContextMenu(event: MouseEvent, node: FileNode): void {
  contextMenu.value = {
    x: event.clientX,
    y: event.clientY,
    node,
  }
}

function handleDownload(path: string): void {
  void store.downloadFile(props.workspaceId, path)
}

function handleRefresh(): void {
  store.refreshAll(props.workspaceId)
}
</script>

<template>
  <div class="flex h-full flex-col bg-card" data-testid="file-explorer-panel">
    <!-- Header -->
    <div class="flex shrink-0 items-center justify-between border-b border-border px-3 py-1.5">
      <span class="text-xs font-medium text-foreground">Files</span>
      <Button variant="ghost" size="icon-sm" class="h-6 w-6" title="Refresh" @click="handleRefresh">
        <RefreshCw :size="12" />
      </Button>
    </div>

    <!-- File tree with drag & drop upload -->
    <FileUploadZone
      :workspace-id="workspaceId"
      target-path="/workspace"
      class="min-h-0 flex-1"
      @uploaded="handleRefresh"
    >
      <ScrollArea class="h-full">
        <FileTree
          :nodes="store.tree"
          :workspace-id="workspaceId"
          @select="handleSelect"
          @contextmenu="handleContextMenu"
        >
          <template v-if="store.loadingPaths.has('/workspace')" #empty>Loading files…</template>
          <template v-else-if="store.loadFailed" #empty>
            Files could not be loaded.
            <button
              type="button"
              class="underline"
              data-testid="files-retry"
              @click="handleRefresh"
            >
              Try again
            </button>
          </template>
        </FileTree>
      </ScrollArea>
    </FileUploadZone>

    <!-- Context menu -->
    <FileContextMenu
      v-if="contextMenu"
      :node="contextMenu.node"
      :x="contextMenu.x"
      :y="contextMenu.y"
      @close="contextMenu = null"
      @download="handleDownload"
      @copy-path="contextMenu = null"
    />
  </div>
</template>

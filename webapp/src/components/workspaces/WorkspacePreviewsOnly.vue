<script setup lang="ts">
/**
 * A workspace another member shares for its web previews only: its name, who
 * shares it and its previews, without chats or tools.
 */
import { computed, onMounted, watch } from 'vue'
import { AppWindow } from '@lucide/vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { workspaceStatusLabel } from '@opencuria/chat-core/workspaceLifecycle'
import { sharedByLabel } from '@opencuria/chat-core/workspaceAccess'
import { SidebarTrigger } from '@/components/ui/sidebar'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import SidePanelPreview from './SidePanelPreview.vue'
import { useProcessesStore } from '@/stores/processes'

const props = defineProps<{ workspace: Workspace }>()

const processesStore = useProcessesStore()
const previews = computed(() =>
  processesStore.processesFor(props.workspace.id).filter((process) => process.preview_url),
)
const loading = computed(
  () => processesStore.isLoading(props.workspace.id) && previews.value.length === 0,
)
const sharedBy = computed(() => sharedByLabel(props.workspace))

function load(): void {
  void processesStore.fetchProcesses(props.workspace.id)
}

onMounted(load)
watch(() => props.workspace.id, load)
</script>

<template>
  <div class="flex h-full min-h-0 flex-col" data-testid="workspace-previews-only">
    <header class="flex shrink-0 items-center gap-1.5 px-1.5 pb-1 pt-2 sm:px-2.5">
      <SidebarTrigger class="shrink-0 text-muted-foreground" />
      <div class="flex min-w-0 flex-1 flex-col justify-center">
        <span class="truncate text-[15px] text-foreground">{{ workspace.name }}</span>
        <span class="truncate text-xs text-muted-foreground"
          >{{ workspaceStatusLabel(workspace)
          }}<template v-if="sharedBy"> · {{ sharedBy }}</template></span
        >
      </div>
    </header>
    <div class="min-h-0 flex-1 border-t border-border">
      <SidePanelPreview v-if="previews.length" :workspace-id="workspace.id" />
      <div v-else-if="loading" class="flex h-full items-center justify-center">
        <LoadingSpinner :size="20" />
      </div>
      <div
        v-else
        class="flex h-full flex-col items-center justify-center gap-2 px-6 text-center"
        data-testid="workspace-previews-only-empty"
      >
        <AppWindow :size="22" class="text-muted-foreground" aria-hidden="true" />
        <p class="text-sm text-foreground">No previews yet</p>
        <p class="max-w-xs text-xs text-muted-foreground">
          Apps that run in this workspace appear here.
        </p>
      </div>
    </div>
  </div>
</template>

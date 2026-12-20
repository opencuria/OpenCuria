<script setup lang="ts">
/**
 * WorkspaceSidePanel — collapsible, horizontally resizable panel docked to
 * the right of the workspace chat.
 *
 * Hosts the Git (productive backend integration), Desktop (live
 * view), Preview (web apps of the workspace, once one has a preview),
 * Terminal and Files tabs. The panel is a full-height column:
 * its tab bar spans the full panel width at the top (same bg-card surface
 * as the content), so the chat header buttons always sit left of the
 * panel. Closing happens via the
 * side-panel toggle in the chat header; below the lg breakpoint (where the
 * panel overlays the chat full-width and covers that toggle) the tab bar
 * shows its own close button. Tab contents are lazily mounted and kept
 * alive via v-show so the terminal session and desktop stream survive tab
 * switches and panel collapse.
 */
import { computed, ref, watch } from 'vue'
import type { CSSProperties } from 'vue'
import { usePointerDrag } from '@/composables/usePointerDrag'
import { useProcessesStore } from '@/stores/processes'
import { useSidePanelStore } from '@/stores/sidePanel'
import { useWorkspaceLayoutStore } from '@/stores/workspaceLayout'
import { DEFAULT_PANEL_WIDTH, MIN_PANEL_WIDTH } from '@/lib/sidePanel'
import type { SidePanelTab } from '@/lib/sidePanel'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Button } from '@/components/ui/button'
import { lazyComponent } from '@/components/common/lazyComponent'
import {
  AppWindow,
  ArrowLeft,
  ArrowRight,
  GitBranch,
  Monitor,
  TerminalSquare,
  FolderTree,
  PanelRightClose,
  X,
} from '@lucide/vue'

const WorkspaceTerminal = lazyComponent(() => import('./WorkspaceTerminal.vue'))
const SidePanelDesktop = lazyComponent(() => import('./SidePanelDesktop.vue'))
const SidePanelPreview = lazyComponent(() => import('./SidePanelPreview.vue'))
const FileExplorerPanel = lazyComponent(() => import('@/components/files/FileExplorerPanel.vue'))
const GitPanel = lazyComponent(() => import('@/components/git/GitPanel.vue'))

const props = withDefaults(
  defineProps<{
    workspaceId: string
    chatOpen?: boolean
    chatOnLeft?: boolean
    leftChatTarget?: HTMLElement | null
  }>(),
  { chatOpen: false, chatOnLeft: false, leftChatTarget: null },
)

const emit = defineEmits<{ 'close-chat': []; 'move-chat': [] }>()

const sidePanel = useSidePanelStore()
const layout = useWorkspaceLayoutStore()
const processes = useProcessesStore()
const chatOnRight = computed(() => props.chatOpen && !props.chatOnLeft)

const allTabs = [
  { id: 'git', label: 'Git', icon: GitBranch },
  { id: 'desktop', label: 'Desktop', icon: Monitor },
  { id: 'preview', label: 'Preview', icon: AppWindow },
  { id: 'terminal', label: 'Terminal', icon: TerminalSquare },
  { id: 'files', label: 'Files', icon: FolderTree },
] as const

// The Preview tab needs to know the workspace's web apps.
watch(
  () => props.workspaceId,
  (workspaceId) => {
    if (workspaceId) void processes.fetchProcesses(workspaceId)
  },
  { immediate: true },
)

/** The Preview tab appears once a web app of the workspace has a preview. */
const tabs = computed(() => {
  const previews =
    sidePanel.activeTab === 'preview' ||
    processes.processesFor(props.workspaceId).some((process) => process.preview_url)
  return allTabs.filter((tab) => tab.id !== 'preview' || previews)
})

// Lazily mount tab contents on first activation, then keep them alive.
const mountedTabs = ref<Set<SidePanelTab>>(new Set())
watch(
  () => [sidePanel.activeTab, sidePanel.isOpen, chatOnRight.value] as const,
  ([tab, open, chatOpen]) => {
    if (open && !chatOpen) mountedTabs.value.add(tab)
  },
  { immediate: true },
)

function handleTabChange(value: string | number): void {
  sidePanel.setTab(value as SidePanelTab)
}

// --- Horizontal resize (left edge) ---

const panelStyle = computed<CSSProperties>(() => {
  if (!layout.isWideLayout) return {}
  return { width: `${String(layout.rightWidth)}px` }
})

function resizeFromPointer(event: PointerEvent): void {
  const handle = event.currentTarget
  const panel = handle instanceof Element ? handle.parentElement : null
  const right = panel?.getBoundingClientRect().right ?? 0
  layout.setRightWidth((right === 0 ? window.innerWidth : right) - event.clientX)
}

const {
  dragging: isResizing,
  onPointerDown: onResizePointerDown,
  onPointerMove: onResizePointerMove,
  onPointerUp: onResizePointerUp,
} = usePointerDrag({
  accepts: (event) => layout.isWideLayout && event.button === 0,
  start: resizeFromPointer,
  move: resizeFromPointer,
  end: () => {
    sidePanel.persistWidth()
  },
})

function onResizeDoubleClick(): void {
  layout.setRightWidth(DEFAULT_PANEL_WIDTH)
  sidePanel.persistWidth()
}

function onResizeKeydown(event: KeyboardEvent): void {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  event.preventDefault()
  layout.setRightWidth(layout.rightWidth + (event.key === 'ArrowLeft' ? 16 : -16))
  sidePanel.persistWidth()
}
</script>

<template>
  <div
    class="relative flex h-full min-h-0 min-w-0 shrink-0 flex-col border-l border-border bg-card"
    :class="[
      { 'select-none': isResizing },
      chatOnRight
        ? 'max-lg:h-1/2 max-lg:w-full max-lg:border-t max-lg:border-l-0'
        : 'max-lg:fixed max-lg:inset-y-0 max-lg:right-0 max-lg:z-30 max-lg:w-full',
    ]"
    :style="panelStyle"
    data-testid="workspace-side-panel"
  >
    <!-- Resize handle (left edge) -->
    <div
      data-testid="side-panel-resize-handle"
      role="separator"
      tabindex="0"
      aria-orientation="vertical"
      aria-label="Resize panel"
      :aria-valuemin="MIN_PANEL_WIDTH"
      :aria-valuemax="layout.rightMaxWidth"
      :aria-valuenow="layout.rightWidth"
      title="Drag to resize panel"
      class="absolute -left-0.5 top-0 z-30 hidden h-full w-1 cursor-col-resize touch-none bg-transparent transition-colors hover:bg-primary focus-visible:bg-primary focus-visible:outline-none lg:block"
      :class="{ 'bg-primary': isResizing }"
      @pointerdown="onResizePointerDown"
      @pointermove="onResizePointerMove"
      @pointerup="onResizePointerUp"
      @pointercancel="onResizePointerUp"
      @lostpointercapture="onResizePointerUp"
      @keydown="onResizeKeydown"
      @dblclick="onResizeDoubleClick"
    />

    <!-- Tab bar (full panel width; closing happens via the chat header toggle) -->
    <div
      v-show="!chatOnRight"
      class="flex shrink-0 items-center gap-1 border-b border-border px-2 py-1.5"
    >
      <Tabs
        :model-value="sidePanel.activeTab"
        class="min-w-0 flex-1"
        @update:model-value="handleTabChange"
      >
        <TabsList class="w-full">
          <TabsTrigger
            v-for="tab in tabs"
            :key="tab.id"
            :value="tab.id"
            class="min-w-0 gap-1.5"
            :data-testid="`side-panel-tab-${tab.id}`"
          >
            <component :is="tab.icon" />
            <span class="truncate">{{ tab.label }}</span>
          </TabsTrigger>
        </TabsList>
      </Tabs>
      <!-- Below lg the panel overlays the chat header toggle, so it needs its own close button -->
      <Button
        variant="ghost"
        size="icon-sm"
        class="h-6 w-6 shrink-0 lg:hidden"
        title="Close panel"
        data-testid="side-panel-close"
        @click="sidePanel.close()"
      >
        <PanelRightClose :size="14" />
      </Button>
    </div>

    <!-- Tab contents (lazy mounted, kept alive) -->
    <div v-show="!chatOnRight" class="min-h-0 flex-1" data-testid="workspace-side-panel-tools">
      <GitPanel
        v-if="mountedTabs.has('git')"
        v-show="sidePanel.activeTab === 'git'"
        :workspace-id="props.workspaceId"
      />
      <SidePanelDesktop
        v-if="mountedTabs.has('desktop')"
        v-show="sidePanel.activeTab === 'desktop'"
        :workspace-id="props.workspaceId"
        class="h-full"
      />
      <SidePanelPreview
        v-if="mountedTabs.has('preview')"
        v-show="sidePanel.activeTab === 'preview'"
        :workspace-id="props.workspaceId"
        class="h-full"
      />
      <WorkspaceTerminal
        v-if="mountedTabs.has('terminal')"
        v-show="sidePanel.activeTab === 'terminal'"
        :workspace-id="props.workspaceId"
      />
      <FileExplorerPanel
        v-if="mountedTabs.has('files')"
        v-show="sidePanel.activeTab === 'files'"
        :workspace-id="props.workspaceId"
      />
    </div>

    <Teleport :to="leftChatTarget ?? 'body'" :disabled="!chatOnLeft || !leftChatTarget">
      <section
        v-show="chatOpen"
        class="absolute inset-0 z-20 flex min-h-0 min-w-0 flex-col bg-background"
        aria-label="Workspace chat"
        data-testid="workspace-sidebar-chat"
      >
        <header
          class="flex h-10 min-w-0 shrink-0 items-center gap-1 border-b border-border bg-card px-3"
        >
          <Button
            variant="ghost"
            size="icon-sm"
            class="hidden size-6 shrink-0 lg:inline-flex"
            :title="chatOnLeft ? 'Move chat to right' : 'Move chat to left'"
            :aria-label="chatOnLeft ? 'Move chat to right' : 'Move chat to left'"
            data-testid="sidebar-chat-move"
            @click="emit('move-chat')"
          >
            <ArrowRight v-if="chatOnLeft" :size="14" />
            <ArrowLeft v-else :size="14" />
          </Button>
          <div class="flex min-w-0 flex-1 items-center gap-1 text-xs font-medium">
            <slot name="chat-header">Chat</slot>
          </div>
          <Button
            variant="ghost"
            size="icon-sm"
            class="size-6 shrink-0"
            title="Close chat"
            aria-label="Close chat"
            data-testid="sidebar-chat-close"
            @click="emit('close-chat')"
            ><X :size="14"
          /></Button>
        </header>
        <div class="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden"><slot name="chat" /></div>
      </section>
    </Teleport>
  </div>
</template>

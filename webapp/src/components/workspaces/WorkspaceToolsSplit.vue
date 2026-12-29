<script setup lang="ts">
/**
 * WorkspaceToolsSplit — chat/home column plus the Git/Desktop/Terminal/Files
 * side panel. Moves the existing chat into the side panel while editing,
 * retaining its mounted instance. Owns tool-store reset when the workspace
 * changes or this host unmounts.
 */
import {
  computed,
  inject,
  onBeforeUnmount,
  onMounted,
  onUnmounted,
  ref,
  watch,
  watchEffect,
} from 'vue'
import DesktopSurface from '@/components/workspaces/DesktopSurface.vue'
import WorkspaceDesktop from '@/components/workspaces/WorkspaceDesktop.vue'
import { useDesktopStore } from '@/stores/desktop'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { useGitStore } from '@/stores/git'
import { useSidePanelStore } from '@/stores/sidePanel'
import { useEditorStore } from '@/stores/editor'
import { useWorkspaceStore } from '@/stores/workspaces'
import EditorTabs from '@/components/editor/EditorTabs.vue'
import { lazyComponent } from '@/components/common/lazyComponent'
import { sidebarChatTargetKey, useWorkspaceLayoutStore } from '@/stores/workspaceLayout'

const WorkspaceEditor = lazyComponent(() => import('@/components/editor/WorkspaceEditor.vue'))
const WorkspaceSidePanel = lazyComponent(
  () => import('@/components/workspaces/WorkspaceSidePanel.vue'),
)

const props = defineProps<{
  workspaceId: string
}>()

const sidePanelStore = useSidePanelStore()
const layout = useWorkspaceLayoutStore()
const leftChatTarget = inject(sidebarChatTargetKey, ref<HTMLElement | null>(null))
const desktopStore = useDesktopStore()
const fileExplorerStore = useFileExplorerStore()
const gitStore = useGitStore()
const editorStore = useEditorStore()
const workspaceStore = useWorkspaceStore()
/**
 * While only the runner is away the tools stay as they are: open shells and
 * unsaved work outlast a restart of the runner.
 */
const running = computed(() => workspaceStore.workspaceRuns(props.workspaceId))
const usable = computed(() => workspaceStore.canUseWorkspace(props.workspaceId))
const workspaceEditor = ref<{
  save: () => Promise<void>
  reload: () => void
  download: () => void
} | null>(null)
const sidebarChatOpen = ref(false)
const sidebarChatTarget = ref<HTMLElement | null>(null)
watch(
  () => props.workspaceId,
  (id) => {
    editorStore.setWorkspace(id)
  },
  { immediate: true },
)

const fileMutations = new Set([
  'stage',
  'unstage',
  'stageAll',
  'unstageAll',
  'discard',
  'discardAll',
  'commit',
  'pull',
  'sync',
  'checkoutBranch',
  'checkoutCommit',
  'checkoutRemoteBranch',
  'mergeIntoCurrent',
  'mergeCurrentInto',
  'mergeAbort',
  'applyStash',
  'popStash',
  'createBranchFromStash',
])
const stopGitActions = gitStore.$onAction(({ name, after }) => {
  if (!fileMutations.has(name)) return
  const id = props.workspaceId
  after((success) => {
    if (success && id === props.workspaceId) void editorStore.refreshWorkspaceFiles(id)
  })
})

function refreshActiveFile(): void {
  if (!usable.value || !editorStore.isOpen || document.visibilityState !== 'visible') return
  const tab = editorStore.activeTab
  if (tab && !tab.dirty && !tab.loading && !tab.saving && !tab.busy)
    void editorStore.reloadTab(tab.id)
}
onMounted(() => {
  window.addEventListener('focus', refreshActiveFile)
})
watch(usable, refreshActiveFile)

const showingEditor = computed(() => running.value && editorStore.isOpen)
const showingSidebarChat = computed(() => showingEditor.value && sidebarChatOpen.value)
const chatOnLeft = computed(() => layout.leftChatDocked && Boolean(leftChatTarget.value))
const showingRightSidebarChat = computed(() => showingSidebarChat.value && !chatOnLeft.value)
const showSidePanel = computed(
  () => running.value && (sidePanelStore.hasOpened || showingSidebarChat.value),
)
const sidePanelVisible = computed(() => sidePanelStore.isOpen || showingRightSidebarChat.value)

watchEffect(() => {
  layout.sidebarChatOpen = showingSidebarChat.value
  layout.rightPanelVisible = showSidePanel.value && sidePanelVisible.value
})

function toggleSidebarChat(): void {
  if (showingEditor.value) sidebarChatOpen.value = !sidebarChatOpen.value
}

function toggleSidePanel(): void {
  if (showingRightSidebarChat.value) {
    sidebarChatOpen.value = false
    sidePanelStore.close()
  } else sidePanelStore.toggle()
}

watch(showingEditor, (open) => {
  if (!open) sidebarChatOpen.value = false
})

function resetToolStores(options: { resetDesktop?: boolean } = {}): void {
  // On workspace switches DesktopSurface owns releasing its old runner lease.
  // Resetting this shared store first would erase the old workspace identity,
  // preventing the surface from issuing that release.
  if (options.resetDesktop !== false) desktopStore.reset()
  fileExplorerStore.reset()
  gitStore.reset()
}

watch(running, (runs) => {
  if (!runs) {
    desktopStore.close()
    fileExplorerStore.reset()
    gitStore.reset()
  }
})

watch(
  () => props.workspaceId,
  (newId, oldId) => {
    if (!oldId || newId === oldId) return
    sidebarChatOpen.value = false
    resetToolStores({ resetDesktop: false })
  },
)

// Release layout flags before the next route's host sets up its own layout.
onBeforeUnmount(() => {
  layout.sidebarChatOpen = false
  layout.rightPanelVisible = false
})

onUnmounted(() => {
  stopGitActions()
  window.removeEventListener('focus', refreshActiveFile)
  resetToolStores()
})
</script>

<template>
  <div class="flex h-full min-h-0 flex-1 flex-col">
    <div class="flex min-h-0 min-w-0 flex-1" :class="{ 'max-lg:flex-col': showingSidebarChat }">
      <div class="flex min-h-0 min-w-0 flex-1 flex-col">
        <EditorTabs
          v-if="showingEditor"
          :chat-open="showingSidebarChat"
          :side-panel-open="sidePanelVisible"
          @save="workspaceEditor?.save()"
          @reload="workspaceEditor?.reload()"
          @download="workspaceEditor?.download()"
          @toggle-chat="toggleSidebarChat"
          @toggle-side-panel="toggleSidePanel"
        />
        <div v-show="!showingEditor"><slot name="header" /></div>
        <div class="flex min-h-0 flex-1 flex-col overflow-x-hidden">
          <WorkspaceEditor v-if="showingEditor" ref="workspaceEditor" />
          <Teleport
            :to="sidebarChatTarget ?? 'body'"
            :disabled="!showingSidebarChat || !sidebarChatTarget"
          >
            <div
              v-show="!showingEditor || showingSidebarChat"
              class="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
              data-testid="workspace-chat-content"
            >
              <slot />
            </div>
          </Teleport>
        </div>
      </div>

      <WorkspaceSidePanel
        v-if="showSidePanel"
        v-show="sidePanelVisible"
        :key="workspaceId"
        :workspace-id="workspaceId"
        :chat-open="showingSidebarChat"
        :chat-on-left="chatOnLeft"
        :left-chat-target="leftChatTarget"
        @close-chat="sidebarChatOpen = false"
        @move-chat="layout.moveChat()"
      >
        <template #chat-header><slot name="chat-header">Chat</slot></template>
        <template #chat>
          <div
            ref="sidebarChatTarget"
            class="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
            data-testid="workspace-sidebar-chat-target"
          />
        </template>
      </WorkspaceSidePanel>
    </div>

    <DesktopSurface v-if="running" :key="workspaceId" :workspace-id="workspaceId" />
    <WorkspaceDesktop v-if="running" :workspace-id="workspaceId" />
  </div>
</template>

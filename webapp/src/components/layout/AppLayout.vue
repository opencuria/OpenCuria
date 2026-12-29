<script setup lang="ts">
import { computed, onMounted, onUnmounted, provide, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { useRoute } from 'vue-router'
import AppSidebar from './AppSidebar.vue'
import OpenCuriaLogo from '@/components/branding/OpenCuriaLogo.vue'
import SettingsSheetHost from '@/components/settings/SettingsSheetHost.vue'
import ScheduledTaskDialogHost from './ScheduledTaskDialogHost.vue'
import WorkspaceDraftResumeHost from '@/components/workspaces/WorkspaceDraftResumeHost.vue'
import { SidebarInset, SidebarProvider, SidebarTrigger } from '@/components/ui/sidebar'
import { Separator } from '@/components/ui/separator'
import { useAttentionTabTitle } from '@/composables/useAttentionTabTitle'
import { useNewVersion } from '@/composables/useNewVersion'
import { useHarnessConversationStore } from '@/stores/harnessConversations'
import { useEditorStore } from '@/stores/editor'
import { sidebarChatTargetKey } from '@/stores/workspaceLayout'

const route = useRoute()
const conversationStore = useHarnessConversationStore()
const editorStore = useEditorStore()
provide(sidebarChatTargetKey, ref<HTMLElement | null>(null))
const { attentionCount } = storeToRefs(conversationStore)
useAttentionTabTitle(attentionCount)
useNewVersion()

const showMobileTopBar = computed(() => !route.meta.hideTopBar)
// Chat home ("/", meta.fullBleed) and the thread (workspace-detail) are full
// bleed; other routes opt in with meta.fullBleed.
const isFullBleed = computed(
  () => Boolean(route.meta.fullBleed) || route.name === 'workspace-detail',
)

function protectUnsavedFiles(event: BeforeUnloadEvent): void {
  if (!editorStore.hasUnsavedChanges) return
  // Every current browser asks before leaving once the event is cancelled.
  event.preventDefault()
}
onMounted(() => {
  window.addEventListener('beforeunload', protectUnsavedFiles)
})
onUnmounted(() => {
  window.removeEventListener('beforeunload', protectUnsavedFiles)
})
</script>

<template>
  <SidebarProvider :class="isFullBleed ? 'h-svh overflow-hidden' : undefined">
    <AppSidebar />
    <SidebarInset class="min-w-0" :class="isFullBleed ? 'min-h-0 overflow-hidden' : undefined">
      <header
        v-if="showMobileTopBar"
        class="flex h-14 shrink-0 items-center gap-2 border-b border-border bg-header px-4 lg:hidden"
      >
        <SidebarTrigger />
        <Separator orientation="vertical" class="mr-2 h-4" />
        <OpenCuriaLogo icon-only alt="OpenCuria" class="size-8" />
        <span class="text-sm font-semibold">OpenCuria</span>
      </header>

      <main
        :class="
          isFullBleed
            ? 'flex min-h-0 flex-1 flex-col overflow-hidden p-0'
            : 'min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-4 lg:p-6'
        "
      >
        <RouterView />
      </main>
    </SidebarInset>
    <!-- One settings sheet for the whole app: hosted here, opened from anywhere. -->
    <SettingsSheetHost />
    <ScheduledTaskDialogHost />
    <WorkspaceDraftResumeHost />
  </SidebarProvider>
</template>

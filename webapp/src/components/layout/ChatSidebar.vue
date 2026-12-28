<script setup lang="ts">
/**
 * ChatSidebar — chat-first navigation: brand, new chat, command palette,
 * inbox, workspace-grouped conversations, scheduled tasks, account.
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { CalendarClock as CalendarClockIcon, Layers, Plus, Search } from '@lucide/vue'
import CommandPalette from './CommandPalette.vue'
import InboxSection from './sidebar/InboxSection.vue'
import ConversationWorkspaceList from './sidebar/ConversationWorkspaceList.vue'
import SidebarBrandHeader from './sidebar/SidebarBrandHeader.vue'
import SidebarUserFooter from './sidebar/SidebarUserFooter.vue'
import ScheduledTasksSection from './sidebar/ScheduledTasksSection.vue'
import { Button } from '@/components/ui/button'
import { lazyDialog } from '@/components/common/lazyComponent'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
  SidebarMenuButton,
  SidebarRail,
  useSidebar,
} from '@/components/ui/sidebar'
import { usePolling } from '@/composables/usePolling'
import { useSignOut } from '@/composables/useSignOut'
import { useSidebarWorkspaceCollapse } from '@/composables/useSidebarWorkspaceCollapse'
import { storeToRefs } from 'pinia'
import {
  countableWorkspaces,
  conversationTitle,
  extractInboxConversations,
  isConversationWorkspaceEligible,
} from '@opencuria/chat-core/conversationGroups'
import { useAuthStore } from '@/stores/auth'
import { useHarnessConversationStore } from '@/stores/harnessConversations'
import { useHarnessStore } from '@/stores/harness'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import {
  connect as connectSocket,
  disconnect as disconnectSocket,
  onEvent,
  onReconnect,
  subscribeToWorkspace,
} from '@/services/socket'
import type { HarnessConversation } from '@opencuria/chat-core/harness'
import { workspaceAllows } from '@opencuria/chat-core/workspaceAccess'

// Mounted on first use: the dialog loads runners and images when it mounts.
const CreateWorkspaceDialog = lazyDialog(
  () => import('@/components/workspaces/CreateWorkspaceDialog.vue'),
)

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const workspaceStore = useWorkspaceStore()
const scheduledTaskStore = useScheduledTaskStore()
const { tasks: scheduledTasks } = storeToRefs(scheduledTaskStore)
const conversationStore = useHarnessConversationStore()
const harnessStore = useHarnessStore()
const { isMobile, setOpenMobile } = useSidebar()
const { signOut } = useSignOut()

const searchOpen = ref(false)
const createWorkspaceOpen = ref(false)
const createWorkspaceMounted = ref(false)
const visibleConversationCounts = ref<Record<string, number>>({})
const deleteTarget = ref<HarnessConversation | null>(null)
const { collapsedWorkspaceIds, setCollapsed } = useSidebarWorkspaceCollapse(() =>
  authStore.user?.id && authStore.activeOrganizationId
    ? `${String(authStore.user.id)}:${authStore.activeOrganizationId}`
    : '',
)
const runningWorkspaceIds = computed(
  () =>
    new Set(
      workspaceStore.workspaces
        .filter((workspace) => workspace.status === 'running')
        .map((workspace) => workspace.id),
    ),
)

const inboxConversations = computed(() =>
  extractInboxConversations(conversationStore.conversations, runningWorkspaceIds.value),
)

const workspaceTotal = computed(() => countableWorkspaces(workspaceStore.workspaces).length)

const activeSessionId = computed(() => {
  const query = route.query['session']
  const value = Array.isArray(query) ? query[0] : query
  return typeof value === 'string' ? value : null
})

const activeWorkspaceId = computed(() => {
  if (route.name !== 'workspace-detail') return null
  const id = route.params['id']
  return typeof id === 'string' ? id : null
})

function closeMobileSidebar(): void {
  if (isMobile.value) setOpenMobile(false)
}

function handleNewChat(): void {
  closeMobileSidebar()
  void router.push('/')
}

function handleSelectConversation(conversation: HarnessConversation): void {
  void conversationStore.markAsRead(conversation.session_id)
  closeMobileSidebar()
  void router.push({
    path: `/workspaces/${conversation.workspace_id}`,
    query: { session: conversation.session_id },
  })
}

function handleOpenWorkspace(workspaceId: string): void {
  closeMobileSidebar()
  void router.push({ path: `/workspaces/${workspaceId}` })
}

function handleOpenWorkspaces(): void {
  closeMobileSidebar()
  void router.push('/workspaces')
}

function handleOpenScheduledTasks(): void {
  closeMobileSidebar()
  void router.push('/scheduled-tasks')
}

/** Let the mobile drawer finish closing so the dialog owns focus. */
async function handleNewWorkspace(): Promise<void> {
  if (isMobile.value) {
    setOpenMobile(false)
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          resolve()
        }),
      ),
    )
  }
  createWorkspaceMounted.value = true
  createWorkspaceOpen.value = true
}

function handleCreatedWorkspace(workspaceId: string | null): void {
  if (workspaceId) handleOpenWorkspace(workspaceId)
}

function handleMarkAllRead(): void {
  const visibleWorkspaceIds = new Set(
    workspaceStore.workspaces
      .filter((workspace) => isConversationWorkspaceEligible(workspace, activeWorkspaceId.value))
      .map((workspace) => workspace.id),
  )
  const unread = conversationStore.conversations.filter(
    (row) => row.unread && visibleWorkspaceIds.has(row.workspace_id),
  )
  void Promise.all(unread.map((row) => conversationStore.markAsRead(row.session_id)))
}

async function handleRename(conversation: HarnessConversation, title: string): Promise<void> {
  if (workspaceStore.isWorkspaceTransitioning(conversation.workspace_id)) return
  await harnessStore.renameSession(conversation.session_id, title)
  await conversationStore.fetchConversations()
}

function handleMarkRead(conversation: HarnessConversation): void {
  void conversationStore.markAsRead(conversation.session_id)
}

function handleMarkUnread(conversation: HarnessConversation): void {
  void conversationStore.markAsUnread(conversation.session_id)
}

function requestDelete(conversation: HarnessConversation): void {
  if (workspaceStore.isWorkspaceTransitioning(conversation.workspace_id)) return
  deleteTarget.value = conversation
}

async function confirmDelete(): Promise<void> {
  if (
    !deleteTarget.value ||
    workspaceStore.isWorkspaceTransitioning(deleteTarget.value.workspace_id)
  )
    return
  const sessionId = deleteTarget.value.session_id
  deleteTarget.value = null
  await harnessStore.removeSession(sessionId)
  await conversationStore.fetchConversations()
}

function switchOrganization(orgId: string): void {
  authStore.setActiveOrganization(orgId)
  disconnectSocket()
  connectSocket()
  router.go(0)
}

function handleLogout(): void {
  void signOut()
}

function handleOpenSettings(): void {
  closeMobileSidebar()
  window.dispatchEvent(new CustomEvent('opencuria:open-settings'))
}

const { start: startWorkspacePolling } = usePolling(() => workspaceStore.fetchWorkspaces(), 30000)
const { start: startConvPolling } = usePolling(() => conversationStore.fetchConversations(), 60000)

const cleanupFns: (() => void)[] = []
const workspaceSubscriptions = new Map<string, () => void>()

/** Follow the events of every listed workspace the user may use. */
function subscribeVisibleWorkspaces(): void {
  const ids = new Set<string>([
    ...workspaceStore.workspaces
      .filter((workspace) => workspaceAllows(workspace, 'use'))
      .map((workspace) => workspace.id),
    ...conversationStore.uniqueWorkspaceIds,
  ])
  for (const [workspaceId, release] of workspaceSubscriptions) {
    if (ids.has(workspaceId)) continue
    release()
    workspaceSubscriptions.delete(workspaceId)
  }
  for (const workspaceId of ids) {
    if (workspaceSubscriptions.has(workspaceId)) continue
    workspaceSubscriptions.set(workspaceId, subscribeToWorkspace(workspaceId))
  }
}

/** Conversation list and attention badges follow the harness events. */
function conversationListeners(): (() => void)[] {
  return [
    // Mutations and completed runs emit an invalidation once, rather than
    // requiring a continuous conversations poll while the socket is healthy.
    onEvent('harness.conversations_changed', () => {
      conversationStore.scheduleAttentionRefresh()
    }),
    onReconnect(() => {
      void workspaceStore.fetchWorkspaces()
      // Afresh: a list from before the interruption is not enough.
      conversationStore.scheduleAttentionRefresh()
    }),
    onEvent('harness.session_status', (data) => {
      conversationStore.updateSessionStatus(
        data.session_id,
        data.status,
        harnessStore.viewingSessionId === data.session_id,
      )
      harnessStore.handleSessionStatus(data.session_id, data.status, {
        model: data.model,
        reasoning_effort: data.reasoning_effort,
      })
    }),
    onEvent('harness.permission_required', (data) => {
      const sessionId = data.root_session_id || data.session_id
      if ('decision' in data) {
        conversationStore.clearAttention(sessionId)
        return
      }
      conversationStore.setAttention(sessionId, 'permission')
    }),
    onEvent('harness.question_required', (data) => {
      const sessionId = data.root_session_id || data.session_id
      if (data.status !== 'pending') {
        conversationStore.clearAttention(sessionId)
        return
      }
      conversationStore.setAttention(sessionId, 'question')
    }),
  ]
}

/** Workspace rows follow status, operation, disk and runner events. */
function workspaceListeners(): (() => void)[] {
  return [
    onEvent('workspace:status_changed', (data) => {
      // Owners also hear about workspaces created on another device or tab.
      if (!workspaceStore.workspaces.some((workspace) => workspace.id === data.workspace_id)) {
        void workspaceStore.fetchWorkspaces()
        return
      }
      workspaceStore.handleStatusChanged(data)
    }),
    onEvent('workspace:operation_changed', (data) => {
      workspaceStore.handleOperationChanged(data)
    }),
    // A share was granted, changed or revoked: what the user sees changes.
    onEvent('workspace:sharing_changed', () => {
      void workspaceStore.fetchWorkspaces()
      void conversationStore.fetchConversations()
    }),
    onEvent('workspace:error', (data) => {
      workspaceStore.handleWorkspaceError(data.workspace_id, data.error)
    }),
    onEvent('workspace:disk_usage_changed', (data) => {
      workspaceStore.updateWorkspaceDiskUsage(data.workspace_id, data.disk_usage)
    }),
    onEvent('runner:offline', (data) => {
      workspaceStore.updateWorkspaceRunnerOnline(data.workspace_id, false)
    }),
    onEvent('runner:online', (data) => {
      workspaceStore.updateWorkspaceRunnerOnline(data.workspace_id, true)
    }),
  ]
}

function setupSocketListeners(): void {
  subscribeVisibleWorkspaces()
  cleanupFns.push(...conversationListeners(), ...workspaceListeners())
}

function cleanupSocket(): void {
  for (const release of workspaceSubscriptions.values()) release()
  workspaceSubscriptions.clear()
  cleanupFns.forEach((fn) => {
    fn()
  })
  cleanupFns.length = 0
}

function handleGlobalKeydown(event: KeyboardEvent): void {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    searchOpen.value = true
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleGlobalKeydown)
  setupSocketListeners()
  // `start()` performs the initial requests; don't issue a second eager fetch.
  startWorkspacePolling()
  startConvPolling()
})

onUnmounted(() => {
  window.removeEventListener('keydown', handleGlobalKeydown)
  cleanupSocket()
})

watch(
  [
    () => workspaceStore.workspaces.map((workspace) => workspace.id),
    () => conversationStore.uniqueWorkspaceIds,
  ],
  () => {
    subscribeVisibleWorkspaces()
  },
)
</script>

<template>
  <Sidebar collapsible="icon">
    <SidebarHeader>
      <SidebarBrandHeader @home="closeMobileSidebar" @switch-organization="switchOrganization" />

      <div class="px-2 pt-1 group-data-[collapsible=icon]:hidden">
        <Button class="w-full rounded-xl" size="sm" @click="handleNewChat">
          <Plus class="size-4" />
          New chat
        </Button>
        <button
          type="button"
          class="mt-1.5 flex w-full items-center gap-2 rounded-xl px-2 py-1.5 text-left text-[13px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary"
          @click="searchOpen = true"
        >
          <Search class="size-4 shrink-0" />
          <span class="flex-1 truncate">Search</span>
          <kbd class="rounded border border-border bg-background px-1 text-[10px]">⌘K</kbd>
        </button>
      </div>

      <div class="hidden flex-col items-center gap-1 pt-1 group-data-[collapsible=icon]:flex">
        <SidebarMenuButton tooltip="New chat" @click="handleNewChat">
          <Plus />
        </SidebarMenuButton>
        <SidebarMenuButton tooltip="Search (⌘K)" @click="searchOpen = true">
          <Search />
        </SidebarMenuButton>
        <SidebarMenuButton tooltip="Workspaces" @click="handleOpenWorkspaces">
          <Layers />
        </SidebarMenuButton>
        <SidebarMenuButton
          tooltip="Scheduled tasks"
          data-testid="collapsed-scheduled-tasks"
          @click="handleOpenScheduledTasks"
        >
          <CalendarClockIcon />
        </SidebarMenuButton>
      </div>
    </SidebarHeader>

    <SidebarContent class="group-data-[collapsible=icon]:hidden">
      <div class="flex flex-col gap-3 pb-2">
        <InboxSection
          :conversations="inboxConversations"
          :active-session-id="activeSessionId"
          @select="handleSelectConversation"
          @rename="handleRename"
          @delete="requestDelete"
          @mark-read="handleMarkRead"
          @mark-unread="handleMarkUnread"
        />

        <ConversationWorkspaceList
          v-model:visible-counts="visibleConversationCounts"
          :collapsed-workspace-ids="collapsedWorkspaceIds"
          :workspaces="workspaceStore.workspaces"
          :conversations="conversationStore.conversations"
          :total-count="workspaceTotal"
          :loading="!workspaceStore.loaded"
          :error="workspaceStore.error ?? conversationStore.error"
          :active-session-id="activeSessionId"
          :active-workspace-id="activeWorkspaceId"
          @set-collapsed="setCollapsed"
          @select="handleSelectConversation"
          @rename="handleRename"
          @delete="requestDelete"
          @mark-read="handleMarkRead"
          @mark-unread="handleMarkUnread"
          @mark-all-read="handleMarkAllRead"
          @open="handleOpenWorkspace"
          @open-all="handleOpenWorkspaces"
          @create="handleOpenWorkspaces"
          @new-workspace="handleNewWorkspace"
        />

        <ScheduledTasksSection :tasks="scheduledTasks" @open-all="handleOpenScheduledTasks" />
      </div>
    </SidebarContent>

    <SidebarFooter>
      <SidebarUserFooter @settings="handleOpenSettings" @logout="handleLogout" />
    </SidebarFooter>

    <slot v-if="$slots['rail']" name="rail" />
    <SidebarRail v-else />
  </Sidebar>

  <CommandPalette v-model:open="searchOpen" />

  <CreateWorkspaceDialog
    v-if="createWorkspaceMounted"
    v-model:open="createWorkspaceOpen"
    @created="handleCreatedWorkspace"
  >
    <span class="hidden" aria-hidden="true" />
  </CreateWorkspaceDialog>

  <Dialog
    :open="deleteTarget !== null"
    @update:open="
      (open) => {
        if (!open) deleteTarget = null
      }
    "
  >
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Delete chat?</DialogTitle>
        <DialogDescription>
          "{{ deleteTarget ? conversationTitle(deleteTarget) : '' }}" will be permanently deleted. A
          running session will be cancelled.
        </DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <Button variant="outline" @click="deleteTarget = null">Cancel</Button>
        <Button
          variant="destructive"
          :disabled="
            Boolean(
              deleteTarget && workspaceStore.isWorkspaceTransitioning(deleteTarget.workspace_id),
            )
          "
          @click="confirmDelete"
          >Delete</Button
        >
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

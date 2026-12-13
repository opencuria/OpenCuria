<script setup lang="ts">
import type { ConversationEvents } from './conversationEvents'
/** Shared workspace navigation and chat history, online first. */
import { computed } from 'vue'
import { AlertCircle, CheckCheck, Container, PowerOff, Plus } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import {
  groupConversationsByWorkspace,
  WORKSPACE_CONVERSATION_PAGE_SIZE,
} from '@opencuria/chat-core/conversationGroups'
import type { Workspace } from '@opencuria/client/types/workspaces'
import type { HarnessConversation } from '@opencuria/chat-core/harness'
import ConversationWorkspaceGroup from './ConversationWorkspaceGroup.vue'
import SidebarPlaceholderRow from './SidebarPlaceholderRow.vue'

const props = defineProps<{
  workspaces: Workspace[]
  conversations: HarnessConversation[]
  totalCount: number
  activeSessionId: string | null
  activeWorkspaceId: string | null
  collapsedWorkspaceIds?: string[]
  /** First workspace load still pending; later polls keep the current list. */
  loading?: boolean
  /** Why the workspaces or chats could not be loaded; polling retries. */
  error?: string | null
}>()

const emit = defineEmits<
  ConversationEvents & {
    open: [workspaceId: string]
    'open-all': []
    create: []
    'new-workspace': []
    'mark-all-read': []
    'set-collapsed': [workspaceId: string, collapsed: boolean]
  }
>()

// Controlled by ChatSidebar so closing the mobile drawer does not reset pagination.
const visibleCounts = defineModel<Record<string, number>>('visibleCounts', { default: () => ({}) })

function setVisibleCount(workspaceId: string, count: number): void {
  visibleCounts.value = { ...visibleCounts.value, [workspaceId]: count }
}

const groups = computed(() =>
  groupConversationsByWorkspace(props.workspaces, props.conversations, props.activeWorkspaceId),
)
const hasUnread = computed(() =>
  groups.value.some((group) => group.conversations.some((conversation) => conversation.unread)),
)
</script>

<template>
  <section data-testid="workspace-conversation-list" class="min-w-0 px-2">
    <div class="flex h-7 items-center gap-1">
      <span class="mr-auto text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
        Workspaces
      </span>
      <Tooltip v-if="hasUnread">
        <TooltipTrigger as-child>
          <Button
            variant="ghost"
            size="icon-xs"
            class="text-muted-foreground"
            data-testid="mark-all-read"
            aria-label="Mark all as read"
            @click="emit('mark-all-read')"
          >
            <CheckCheck />
          </Button>
        </TooltipTrigger>
        <TooltipContent>Mark all as read</TooltipContent>
      </Tooltip>
      <Button
        variant="ghost"
        size="icon-xs"
        class="text-muted-foreground"
        data-testid="workspaces-create"
        aria-label="Manage workspaces"
        @click="emit('create')"
      >
        <Plus />
      </Button>
    </div>

    <p
      v-if="props.error"
      role="alert"
      data-testid="workspaces-load-error"
      class="flex items-center gap-2 px-2 py-1 text-xs text-destructive"
    >
      <AlertCircle class="size-3.5 shrink-0" aria-hidden="true" />
      <span class="min-w-0 flex-1 truncate" :title="props.error">{{ props.error }}</span>
    </p>

    <template v-if="groups.length === 0 && !props.error">
      <div
        v-if="props.loading"
        class="space-y-1 py-1"
        aria-label="Loading workspaces"
        data-testid="workspaces-loading"
      >
        <div class="h-8 animate-pulse rounded-lg bg-muted/60" />
        <div class="h-8 w-3/4 animate-pulse rounded-lg bg-muted/40" />
      </div>
      <SidebarPlaceholderRow
        v-else-if="props.totalCount === 0"
        :icon="Container"
        title="Create a workspace"
        description="Your chats will appear here."
        class="mt-1"
        data-testid="sidebar-create-workspace"
        @click="emit('new-workspace')"
      />
      <div v-else class="flex items-center gap-2 px-2 py-2 text-xs text-muted-foreground">
        <PowerOff class="size-3.5 shrink-0 opacity-60" aria-hidden="true" />
        <span>No running workspaces</span>
      </div>
    </template>

    <div class="flex flex-col gap-3 pt-1">
      <ConversationWorkspaceGroup
        v-for="group in groups"
        :key="group.workspaceId"
        :group="group"
        :collapsed="props.collapsedWorkspaceIds?.includes(group.workspaceId) ?? false"
        :visible-count="visibleCounts[group.workspaceId] ?? WORKSPACE_CONVERSATION_PAGE_SIZE"
        :active-session-id="props.activeSessionId"
        :active-workspace-id="props.activeWorkspaceId"
        @update:collapsed="emit('set-collapsed', group.workspaceId, $event)"
        @update:visible-count="setVisibleCount(group.workspaceId, $event)"
        @open="emit('open', $event)"
        @select="emit('select', $event)"
        @rename="(row, title) => emit('rename', row, title)"
        @delete="emit('delete', $event)"
        @mark-read="emit('mark-read', $event)"
        @mark-unread="emit('mark-unread', $event)"
      />
    </div>

    <Button
      v-if="props.totalCount > 0"
      variant="ghost"
      size="sm"
      data-testid="all-workspaces"
      class="mt-2 h-7 w-full justify-start rounded-xl px-2 text-xs font-normal text-muted-foreground"
      @click="emit('open-all')"
    >
      All workspaces ({{ props.totalCount }})
    </Button>
  </section>
</template>

<script setup lang="ts">
/**
 * Ancestor crumbs of a subagent chat (root › … › parent); the chain is
 * shortened to root, an overflow menu and the direct parent.
 */
import { computed } from 'vue'
import { ChevronRight } from '@lucide/vue'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'

const props = defineProps<{
  /** Root → current session chain; the current session gets no crumb. */
  lineage: HarnessSession[]
}>()

const emit = defineEmits<{
  'open-session': [sessionId: string]
}>()

type BreadcrumbCrumb =
  | { kind: 'session'; session: HarnessSession }
  | { kind: 'overflow'; sessions: HarnessSession[] }

const crumbs = computed<BreadcrumbCrumb[]>(() => {
  const ancestors = props.lineage.slice(0, -1)
  const first = ancestors[0]
  const last = ancestors[ancestors.length - 1]
  if (ancestors.length <= 2 || !first || !last) {
    return ancestors.map((session) => ({ kind: 'session' as const, session }))
  }
  return [
    { kind: 'session', session: first },
    { kind: 'overflow', sessions: ancestors.slice(1, -1) },
    { kind: 'session', session: last },
  ]
})

function sessionTitle(session: HarnessSession): string {
  return session.title.trim() || 'Chat'
}

function crumbKey(crumb: BreadcrumbCrumb): string {
  return crumb.kind === 'session' ? crumb.session.id : 'overflow'
}
</script>

<template>
  <template v-for="crumb in crumbs" :key="crumbKey(crumb)">
    <button
      v-if="crumb.kind === 'session'"
      type="button"
      class="min-w-0 max-w-[9rem] shrink truncate text-left text-[15px] font-normal text-muted-foreground transition-colors hover:text-foreground"
      :title="sessionTitle(crumb.session)"
      data-testid="workspace-chat-header-breadcrumb-item"
      :data-session-id="crumb.session.id"
      @click="emit('open-session', crumb.session.id)"
    >
      {{ sessionTitle(crumb.session) }}
    </button>
    <DropdownMenu v-else>
      <DropdownMenuTrigger as-child>
        <button
          type="button"
          class="shrink-0 rounded px-1 text-[15px] leading-none text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          title="More sessions"
          data-testid="workspace-chat-header-breadcrumb-overflow"
        >
          …
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" class="w-56">
        <DropdownMenuItem
          v-for="session in crumb.sessions"
          :key="session.id"
          class="text-xs"
          data-testid="workspace-chat-header-breadcrumb-overflow-item"
          :data-session-id="session.id"
          @select="emit('open-session', session.id)"
        >
          {{ sessionTitle(session) }}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
    <ChevronRight :size="14" class="shrink-0 text-muted-foreground/50" aria-hidden="true" />
  </template>
</template>

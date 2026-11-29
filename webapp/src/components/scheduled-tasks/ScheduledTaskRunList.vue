<script setup lang="ts">
/** Run history of a scheduled task with links to the chats its runs started. */
import { Loader2, RefreshCw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { scheduleRunStatusLabel, type ScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks'

defineProps<{
  runs: ScheduledTaskRun[]
  loading: boolean
  error: string
}>()

const emit = defineEmits<{
  retry: []
  open: [run: ScheduledTaskRun]
}>()

function formatDate(value: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime())
    ? '—'
    : new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date)
}
</script>

<template>
  <div v-if="loading" class="flex items-center gap-2 py-8 text-sm text-muted-foreground">
    <Loader2 class="size-4 animate-spin" />Loading runs…
  </div>
  <div
    v-else-if="error"
    class="flex items-center justify-between gap-3 py-4 text-xs text-destructive"
    role="alert"
    data-testid="task-runs-error"
  >
    <span>{{ error }}</span
    ><Button variant="outline" size="sm" @click="emit('retry')"
      ><RefreshCw class="mr-1 size-3.5" />Retry</Button
    >
  </div>
  <div v-else-if="runs.length" class="divide-y divide-border" data-testid="run-history">
    <div v-for="run in runs" :key="run.id" class="flex items-start gap-3 py-3">
      <span
        class="mt-0.5 size-2 rounded-full"
        :class="
          run.status === 'error'
            ? 'bg-destructive'
            : run.status === 'succeeded'
              ? 'bg-emerald-500'
              : 'bg-muted-foreground'
        "
      />
      <div class="min-w-0 flex-1">
        <p class="text-xs font-medium">
          {{ scheduleRunStatusLabel(run.status)
          }}<span class="ml-2 font-normal text-muted-foreground">{{
            formatDate(run.started_at || run.scheduled_for)
          }}</span>
        </p>
        <p
          v-if="run.error || run.assistant_error"
          class="mt-1 break-words text-xs text-destructive"
        >
          {{ run.assistant_error || run.error }}
        </p>
        <p v-if="run.reason" class="mt-1 text-xs text-muted-foreground">
          {{ run.reason.replace(/_/g, ' ') }}
        </p>
      </div>
      <Button
        v-if="run.session_id"
        variant="outline"
        size="sm"
        class="h-8 shrink-0 rounded-lg"
        :data-testid="`open-run-${run.id}`"
        @click="emit('open', run)"
        >Open chat</Button
      >
    </div>
  </div>
  <p v-else class="py-8 text-center text-sm text-muted-foreground">
    No runs yet. Your first run will appear here.
  </p>
</template>

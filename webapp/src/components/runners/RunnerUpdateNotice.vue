<!--
  RunnerUpdateNotice — one line about the update of a runner the user manages,
  with the button that starts it or the command for its host. Nothing while
  there is nothing to say.
-->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { CircleAlert, CircleArrowUp, CircleCheck, TriangleAlert } from '@lucide/vue'
import type { Runner } from '@opencuria/client/types/runners'
import {
  isRunnerUpdating,
  runnerUpdateNotice,
  type RunnerUpdateNotice,
} from '@opencuria/chat-core/runnerUpdate'
import { useRunnerStore } from '@/stores/runners'
import { Button } from '@/components/ui/button'
import CopyButton from '@/components/common/CopyButton.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'

const props = defineProps<{ runner: Runner }>()
const runnerStore = useRunnerStore()

const starting = ref(false)
/** The update ended while this card was on screen; later the version says it. */
const finished = ref(false)
watch(
  () => props.runner.update,
  (update, before) => {
    if (update?.state !== 'done') finished.value = false
    else if (isRunnerUpdating(before ?? null)) finished.value = true
  },
)

const notice = computed(() => runnerUpdateNotice(props.runner))

const ICONS: Record<Exclude<RunnerUpdateNotice['tone'], 'busy'>, typeof CircleAlert> = {
  info: CircleArrowUp,
  warning: TriangleAlert,
  danger: CircleAlert,
}
const TONES: Record<RunnerUpdateNotice['tone'], string> = {
  info: 'text-muted-foreground',
  busy: 'text-muted-foreground',
  warning: 'text-warning',
  danger: 'text-destructive',
}

async function start(): Promise<void> {
  starting.value = true
  await runnerStore.startRunnerUpdate(props.runner.id)
  starting.value = false
}
</script>

<template>
  <div v-if="notice" class="space-y-2 text-xs" data-testid="runner-update">
    <div class="flex flex-wrap items-center gap-x-3 gap-y-2">
      <p
        :class="['flex min-w-0 flex-1 basis-48 items-start gap-1.5', TONES[notice.tone]]"
        :role="notice.tone === 'danger' ? 'alert' : 'status'"
      >
        <LoadingSpinner v-if="notice.tone === 'busy'" :size="14" class="mt-px shrink-0" />
        <component :is="ICONS[notice.tone]" v-else :size="14" class="mt-px shrink-0" />
        <span class="min-w-0 break-words">{{ notice.text }}</span>
      </p>
      <Button
        v-if="notice.action"
        variant="outline"
        size="sm"
        :disabled="starting"
        data-testid="runner-update-start"
        @click="start"
      >
        {{ notice.action === 'retry' ? 'Try again' : 'Update' }}
      </Button>
    </div>
    <div v-if="notice.command" class="space-y-1">
      <p class="text-muted-foreground">Run on the runner host to update it:</p>
      <div class="flex items-center gap-2">
        <code
          class="min-w-0 flex-1 rounded-md border border-border bg-muted/40 px-2.5 py-1.5 font-mono break-all select-all"
          >{{ notice.command }}</code
        >
        <CopyButton :text="notice.command" label="update command" variant="outline" />
      </div>
    </div>
  </div>
  <p
    v-else-if="finished"
    class="flex items-center gap-1.5 text-xs text-success"
    role="status"
    data-testid="runner-update"
  >
    <CircleCheck :size="14" />
    Updated to {{ runner.version }}
  </p>
</template>

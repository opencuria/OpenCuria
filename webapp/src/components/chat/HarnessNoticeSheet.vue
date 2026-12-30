<script setup lang="ts">
import { computed } from 'vue'
import { AlertCircle, Info, X } from '@lucide/vue'
import { useIntervalFn, useNow } from '@vueuse/core'
import { Button } from '@/components/ui/button'
import type { NoticeSheetState } from '@opencuria/chat-core/composerSheets'
import { availableAgain, noticeSegments } from '@opencuria/chat-core/runNoticeText'

const props = defineProps<{
  notice: NoticeSheetState
  /** Non-interactive when rendered as a peek edge below a higher-priority sheet. */
  peek?: boolean
}>()

const emit = defineEmits<{
  dismiss: [messageId: string]
}>()

/** Keeps "Today" and "Tomorrow" right while the notice stays. */
const now = useNow({ scheduler: (update) => useIntervalFn(update, 60_000) })
const retry = computed(() =>
  props.notice.retryAt ? availableAgain(props.notice.retryAt, now.value) : '',
)
</script>

<template>
  <div class="flex items-start gap-2 px-4 py-3" data-testid="composer-notice-sheet">
    <AlertCircle
      v-if="notice.tone === 'error'"
      :size="14"
      class="mt-0.5 shrink-0 text-destructive"
    />
    <Info v-else :size="14" class="mt-0.5 shrink-0 text-muted-foreground" />
    <div class="min-w-0 flex-1">
      <p
        class="break-words text-sm"
        :class="notice.tone === 'error' ? 'text-destructive' : 'text-foreground'"
        data-testid="composer-notice-text"
      >
        <template v-for="(segment, index) in noticeSegments(notice.text)" :key="index"
          ><a
            v-if="segment.href"
            :href="segment.href"
            target="_blank"
            rel="noopener noreferrer"
            class="underline"
            >{{ segment.text }}</a
          ><template v-else>{{ segment.text }}</template></template
        >
      </p>
      <p
        v-if="retry"
        class="mt-0.5 text-xs text-muted-foreground"
        data-testid="composer-notice-retry"
      >
        {{ retry }}
      </p>
    </div>
    <Button
      v-if="!peek"
      type="button"
      variant="ghost"
      size="icon"
      class="h-7 w-7 shrink-0 text-muted-foreground"
      title="Dismiss"
      data-testid="composer-notice-dismiss"
      @click="emit('dismiss', notice.messageId)"
    >
      <X :size="14" />
    </Button>
  </div>
</template>

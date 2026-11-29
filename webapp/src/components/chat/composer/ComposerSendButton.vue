<script setup lang="ts">
/** One pill: send now, or pick a time from the chevron. */
import { computed } from 'vue'
import { ChevronDown, Send } from '@lucide/vue'
import SendLaterMenu from '@/components/chat/SendLaterMenu.vue'
import { Button } from '@/components/ui/button'

const props = defineProps<{
  canSend: boolean
  title: string
}>()

const emit = defineEmits<{
  send: []
  schedule: [at: Date]
}>()

/** Both halves share one look: primary, or muted while unavailable. */
const tone = computed(() =>
  props.canSend
    ? 'bg-primary text-primary-foreground hover:bg-primary/90'
    : 'bg-muted text-muted-foreground',
)
</script>

<template>
  <div
    role="group"
    class="flex shrink-0 items-center rounded-full"
    :class="canSend ? 'shadow-sm shadow-primary/25' : ''"
    data-testid="composer-send-group"
  >
    <Button
      :disabled="!canSend"
      size="icon"
      class="h-8 w-8 rounded-l-full rounded-r-none border-r-0 shadow-none transition-all active:not-aria-[haspopup]:translate-y-0"
      :class="tone"
      :title="title"
      :aria-label="title"
      data-testid="composer-send"
      @click="emit('send')"
    >
      <Send :size="16" />
    </Button>
    <SendLaterMenu :disabled="!canSend" @pick="emit('schedule', $event)">
      <Button
        :disabled="!canSend"
        size="icon"
        class="relative h-8 w-6 rounded-l-none rounded-r-full border-l-0 shadow-none transition-all before:absolute before:inset-y-2 before:left-0 before:w-px before:bg-current before:opacity-30"
        :class="tone"
        title="Send later"
        aria-label="Send later"
        data-testid="composer-send-later"
      >
        <ChevronDown :size="14" />
      </Button>
    </SendLaterMenu>
  </div>
</template>

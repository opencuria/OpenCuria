<script setup lang="ts">
/** The text inside a calendar block: time or series summary, task name and run status. */
import { computed } from 'vue'
import { describeSeries, formatMinutes, isSeries } from '@/lib/scheduleCalendar'
import type { CalendarBlock } from '@/lib/scheduleCalendar'
import { runStatus, statusIcon } from './scheduleBlockStatus'

const props = defineProps<{
  block: CalendarBlock
  name: string
}>()

const status = computed(() => statusIcon(runStatus(props.block)))
const series = computed(() => isSeries(props.block))

const seriesTitle = computed(() => {
  const failed = props.block.occurrences.filter((item) => item.run?.status === 'error').length
  return [
    `${formatMinutes(props.block.start)}–${formatMinutes(props.block.end)}`,
    describeSeries(props.block).toLowerCase(),
    failed ? `${String(failed)} failed` : '',
  ]
    .filter(Boolean)
    .join(' · ')
})
</script>

<template>
  <span
    v-if="series"
    class="flex h-fit min-w-0 flex-1 items-center gap-1 py-[3px] pr-1.5 pl-2.5"
    :title="seriesTitle"
  >
    <span class="min-w-0 truncate"
      ><span class="font-medium">{{ name }}</span
      ><span class="text-muted-foreground"> · {{ describeSeries(block).toLowerCase() }}</span></span
    >
    <component
      :is="status.icon"
      v-if="status"
      class="ml-auto size-3 shrink-0"
      :class="status.class"
    />
  </span>
  <span v-else class="flex min-w-0 flex-1 items-center gap-1 px-1.5 py-[3px]">
    <span class="shrink-0 font-medium text-muted-foreground tabular-nums">{{
      formatMinutes(block.start)
    }}</span>
    <span class="min-w-0 truncate font-medium">{{ name }}</span>
    <component
      :is="status.icon"
      v-if="status"
      class="ml-auto size-3 shrink-0"
      :class="status.class"
    />
  </span>
</template>

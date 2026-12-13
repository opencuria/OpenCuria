<!--
  ScheduleToolbar — period navigation, time zone and workspace filter above
  the schedule calendar.
-->
<script setup lang="ts">
import { ChevronLeft, ChevronRight, Globe } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { ALL_WORKSPACES, BROWSER_ZONE } from '@/lib/scheduleCalendar'

defineProps<{
  /** The shown period contains today. */
  showsToday: boolean
  /** One day per page instead of a week. */
  singleDay: boolean
  rangeLabel: string
  /** Zone the calendar shows times in. */
  zone: string
  browserZone: string
  zoneOptions: string[]
  workspaces: { id: string; name: string }[]
  colors: Map<string, string>
}>()
/** Stored zone choice: {@link BROWSER_ZONE} or an IANA zone. */
const zoneChoice = defineModel<string>('zoneChoice', { required: true })
/** {@link ALL_WORKSPACES} or a workspace ID. */
const workspaceFilter = defineModel<string>('workspaceFilter', { required: true })
const emit = defineEmits<{
  today: []
  navigate: [direction: -1 | 1]
}>()
</script>

<template>
  <div
    class="flex min-h-12 shrink-0 flex-wrap items-center gap-1.5 border-b border-border px-3 py-2"
  >
    <Button
      variant="outline"
      size="sm"
      :disabled="showsToday"
      data-testid="schedule-today"
      @click="emit('today')"
      >Today</Button
    >
    <Button
      variant="ghost"
      size="icon-sm"
      :aria-label="singleDay ? 'Previous day' : 'Previous week'"
      data-testid="schedule-prev"
      @click="emit('navigate', -1)"
      ><ChevronLeft
    /></Button>
    <Button
      variant="ghost"
      size="icon-sm"
      :aria-label="singleDay ? 'Next day' : 'Next week'"
      data-testid="schedule-next"
      @click="emit('navigate', 1)"
      ><ChevronRight
    /></Button>
    <h3 class="ml-1 min-w-0 truncate text-sm font-semibold" data-testid="schedule-range">
      {{ rangeLabel }}
    </h3>
    <div class="flex w-full items-center gap-1.5 sm:ml-auto sm:w-auto">
      <Select v-model="zoneChoice">
        <SelectTrigger
          size="sm"
          class="min-w-0 flex-1 rounded-lg sm:w-44 sm:flex-none"
          :title="`Times shown in ${zone}`"
          aria-label="Time zone"
          data-testid="schedule-time-zone"
          ><Globe class="size-3.5 text-muted-foreground" /><SelectValue
        /></SelectTrigger>
        <SelectContent>
          <SelectItem :value="BROWSER_ZONE">Browser · {{ browserZone }}</SelectItem>
          <SelectItem v-for="option in zoneOptions" :key="option" :value="option">{{
            option
          }}</SelectItem>
        </SelectContent>
      </Select>
      <Select v-if="workspaces.length > 1" v-model="workspaceFilter">
        <SelectTrigger
          size="sm"
          class="min-w-0 flex-1 rounded-lg sm:w-48 sm:flex-none"
          aria-label="Filter by workspace"
          data-testid="schedule-workspace-filter"
          ><SelectValue
        /></SelectTrigger>
        <SelectContent>
          <SelectItem :value="ALL_WORKSPACES">All workspaces</SelectItem>
          <SelectItem v-for="workspace in workspaces" :key="workspace.id" :value="workspace.id"
            ><span class="flex min-w-0 items-center gap-2"
              ><span
                class="size-2 shrink-0 rounded-full"
                :style="{ backgroundColor: colors.get(workspace.id) }"
              /><span class="truncate">{{ workspace.name }}</span></span
            ></SelectItem
          >
        </SelectContent>
      </Select>
    </div>
  </div>
</template>

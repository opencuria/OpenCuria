<script setup lang="ts">
/** Repeating schedule: the interval and an optional daily time window. */
import { Switch } from '@/components/ui/switch'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { INTERVAL_OPTIONS, type ScheduleDraft } from '@opencuria/chat-core/scheduleDrafts'

defineProps<{
  schedule: ScheduleDraft
  busy: boolean
  /** Validation message of the time window ('' when valid). */
  windowError: string
}>()

const emit = defineEmits<{
  update: [key: keyof ScheduleDraft, value: ScheduleDraft[keyof ScheduleDraft]]
}>()

const HOURS = Array.from({ length: 25 }, (_, hour) => ({
  value: hour,
  label: `${String(hour).padStart(2, '0')}:00`,
}))

function updateSchedule<K extends keyof ScheduleDraft>(key: K, value: ScheduleDraft[K]): void {
  emit('update', key, value)
}
</script>

<template>
  <div class="flex flex-wrap items-end gap-x-4 gap-y-3">
    <label class="block space-y-1.5"
      ><span class="block text-xs font-medium">Every</span>
      <Select
        :model-value="schedule.interval"
        :disabled="busy"
        @update:model-value="updateSchedule('interval', String($event))"
      >
        <SelectTrigger class="h-9 w-36 rounded-lg" data-testid="task-interval"
          ><SelectValue
        /></SelectTrigger>
        <SelectContent
          ><SelectItem
            v-for="option in INTERVAL_OPTIONS"
            :key="option.value"
            :value="option.value"
            >{{ option.label }}</SelectItem
          ></SelectContent
        >
      </Select>
    </label>
    <div class="space-y-1.5">
      <label class="flex h-[18px] items-center gap-2 text-xs font-medium"
        ><Switch
          :model-value="schedule.window_enabled"
          class="scale-90"
          data-testid="task-window-enabled"
          @update:model-value="updateSchedule('window_enabled', $event)"
        />Only between</label
      >
      <div
        class="flex items-center gap-1.5 text-xs text-muted-foreground"
        :class="schedule.window_enabled ? '' : 'opacity-50'"
      >
        <Select
          :model-value="String(schedule.window_start)"
          :disabled="busy || !schedule.window_enabled"
          @update:model-value="updateSchedule('window_start', Number($event))"
        >
          <SelectTrigger
            class="h-9 w-24 rounded-lg"
            aria-label="Start hour"
            data-testid="task-window-start"
            ><SelectValue
          /></SelectTrigger>
          <SelectContent
            ><SelectItem
              v-for="hour in HOURS.slice(0, 24)"
              :key="hour.value"
              :value="String(hour.value)"
              >{{ hour.label }}</SelectItem
            ></SelectContent
          >
        </Select>
        and
        <Select
          :model-value="String(schedule.window_end)"
          :disabled="busy || !schedule.window_enabled"
          @update:model-value="updateSchedule('window_end', Number($event))"
        >
          <SelectTrigger
            class="h-9 w-24 rounded-lg"
            aria-label="End hour"
            data-testid="task-window-end"
            ><SelectValue
          /></SelectTrigger>
          <SelectContent
            ><SelectItem
              v-for="hour in HOURS.slice(1)"
              :key="hour.value"
              :value="String(hour.value)"
              >{{ hour.label }}</SelectItem
            ></SelectContent
          >
        </Select>
      </div>
    </div>
    <span v-if="schedule.window_enabled && windowError" class="w-full text-xs text-destructive">{{
      windowError
    }}</span>
  </div>
</template>

<script setup lang="ts">
/** Schedule section of the scheduled-task editor: repeat mode, times, time zone and preview. */
import { computed } from 'vue'
import { Plus, X } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  COMMON_TIME_ZONES,
  isValidTimeZone,
  onceOccurrence,
  WEEKDAYS,
} from '@opencuria/chat-core/scheduledTasks'
import {
  CRON_PRESETS,
  describeScheduleDraft,
  FREQUENT_RUNS_PER_DAY,
  INTERVAL_OPTIONS,
  maxRunsPerDay,
  MAX_SCHEDULE_TIMES,
  nextScheduleTime,
  onceScheduleError,
  scheduleDraftToCron,
  scheduleDraftWithMode,
  upcomingScheduleRuns,
  validateScheduleDraft,
  type ScheduleDraft,
  type ScheduleMode,
} from '@opencuria/chat-core/scheduleDrafts'

const props = defineProps<{
  schedule: ScheduleDraft
  timezone: string
  enabled: boolean
  errors: Record<string, string>
  busy: boolean
  /** The saved task's next run, shown while the schedule is unchanged. */
  nextRunAt: string | null
}>()

const emit = defineEmits<{
  update: [key: keyof ScheduleDraft, value: ScheduleDraft[keyof ScheduleDraft]]
  'update:timezone': [value: string]
  'update:enabled': [value: boolean]
}>()

const SCHEDULE_MODES: { value: ScheduleMode; label: string }[] = [
  { value: 'once', label: 'Once' },
  { value: 'times', label: 'At set times' },
  { value: 'interval', label: 'Repeating' },
  { value: 'cron', label: 'Custom (cron)' },
]
const HOURS = Array.from({ length: 25 }, (_, hour) => ({
  value: hour,
  label: `${String(hour).padStart(2, '0')}:00`,
}))

const timezoneValid = computed(() => isValidTimeZone(props.timezone))
const scheduleErrors = computed(() => validateScheduleDraft(props.schedule))
const scheduleCron = computed(() => scheduleDraftToCron(props.schedule))
const scheduleSummary = computed(() => describeScheduleDraft(props.schedule))
const runsPerDay = computed(() =>
  Object.keys(scheduleErrors.value).length ? 0 : maxRunsPerDay(scheduleCron.value),
)
const onceAt = computed(() =>
  props.schedule.mode === 'once'
    ? onceOccurrence(props.schedule.date, props.schedule.times[0] ?? '', props.timezone)
    : null,
)
const onceEnded = computed(() => onceAt.value !== null && onceAt.value <= new Date())
/** A one-time run must exist and, while enabled, lie ahead. */
function onceTimingError(now = new Date()): string {
  return onceScheduleError(props.schedule, props.timezone, props.enabled, now)
}
const onceError = computed(() => onceTimingError())
const upcomingRuns = computed<Date[]>(() =>
  upcomingScheduleRuns(props.schedule, props.timezone, {
    nextRunAt: props.nextRunAt,
  }),
)
function formatRunTime(date: Date, withDay: boolean): string {
  return new Intl.DateTimeFormat(undefined, {
    timeZone: props.timezone,
    ...(withDay ? { weekday: 'short', month: 'short', day: 'numeric' } : {}),
    hour: 'numeric',
    minute: '2-digit',
  }).format(date)
}
const localDayKey = (date: Date): string =>
  new Intl.DateTimeFormat('en-CA', { timeZone: props.timezone }).format(date)
const previewText = computed(() => {
  if (upcomingRuns.value[0])
    return `${formatRunTime(upcomingRuns.value[0], true)} in ${props.timezone}`
  return onceEnded.value ? 'None' : 'Choose a valid time'
})
const laterRunsText = computed(() =>
  upcomingRuns.value
    .slice(1)
    .map((date, index) =>
      formatRunTime(date, localDayKey(date) !== localDayKey(upcomingRuns.value[index]!)),
    )
    .join(' · '),
)

function toggleWeekday(day: number): void {
  const days = new Set(props.schedule.weekdays)
  if (days.has(day)) days.delete(day)
  else days.add(day)
  updateSchedule(
    'weekdays',
    [...days].sort((a, b) => a - b),
  )
}
function updateSchedule<K extends keyof ScheduleDraft>(key: K, value: ScheduleDraft[K]): void {
  emit('update', key, value)
}
function setScheduleMode(mode: ScheduleMode): void {
  const next = scheduleDraftWithMode(props.schedule, mode, props.timezone)
  updateSchedule('cron_expression', next.cron_expression)
  updateSchedule('date', next.date)
  updateSchedule('mode', next.mode)
}
function setTime(index: number, value: string): void {
  const times = [...props.schedule.times]
  times[index] = value
  updateSchedule('times', times)
}
function addTime(): void {
  const times = props.schedule.times
  updateSchedule('times', [...times, nextScheduleTime(times)])
}
function removeTime(index: number): void {
  updateSchedule(
    'times',
    props.schedule.times.filter((_, item) => item !== index),
  )
}
</script>

<template>
  <section class="space-y-3 border-t border-border pt-3" aria-labelledby="schedule-heading">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h3 id="schedule-heading" class="text-xs font-semibold">Schedule</h3>
      <div
        role="radiogroup"
        aria-label="Repeat"
        class="inline-flex rounded-lg border border-border bg-muted/40 p-0.5"
        data-testid="schedule-mode"
      >
        <button
          v-for="option in SCHEDULE_MODES"
          :key="option.value"
          type="button"
          role="radio"
          class="h-7 rounded-md px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-primary"
          :class="
            schedule.mode === option.value
              ? 'bg-background text-foreground shadow-sm'
              : 'text-muted-foreground hover:text-foreground'
          "
          :aria-checked="schedule.mode === option.value"
          :data-testid="`schedule-mode-${option.value}`"
          @click="setScheduleMode(option.value)"
        >
          {{ option.label }}
        </button>
      </div>
    </div>

    <div v-if="schedule.mode === 'times' || schedule.mode === 'interval'" class="space-y-1.5">
      <span class="block text-xs font-medium">Days</span>
      <div class="flex flex-wrap items-center gap-1.5" data-testid="weekday-picker">
        <Button
          v-for="day in WEEKDAYS"
          :key="day.value"
          variant="outline"
          size="sm"
          class="h-9 min-w-9 rounded-md px-2 text-xs"
          :class="
            schedule.weekdays.includes(day.value)
              ? 'border-primary/50 bg-primary/10 text-primary'
              : 'border-border text-muted-foreground'
          "
          :aria-pressed="schedule.weekdays.includes(day.value)"
          :data-testid="`weekday-${day.value}`"
          @click="toggleWeekday(day.value)"
        >
          {{ day.label }}</Button
        ><Button
          variant="ghost"
          size="sm"
          class="h-8 rounded-lg px-2 text-xs"
          data-testid="weekdays-weekdays"
          @click="updateSchedule('weekdays', [0, 1, 2, 3, 4])"
          >Mon–Fri</Button
        ><Button
          variant="ghost"
          size="sm"
          class="h-8 rounded-lg px-2 text-xs"
          data-testid="weekdays-all"
          @click="updateSchedule('weekdays', [0, 1, 2, 3, 4, 5, 6])"
          >Every day</Button
        >
      </div>
      <span v-if="errors['weekdays']" class="text-xs text-destructive">{{
        errors['weekdays']
      }}</span>
    </div>

    <div v-if="schedule.mode === 'once'" class="flex flex-wrap items-end gap-x-3 gap-y-1.5">
      <label class="block space-y-1.5"
        ><span class="block text-xs font-medium">Date</span
        ><Input
          type="date"
          :model-value="schedule.date"
          class="h-9 w-[10.5rem] rounded-lg"
          data-testid="task-date"
          @update:model-value="updateSchedule('date', String($event))"
      /></label>
      <label class="block space-y-1.5"
        ><span class="block text-xs font-medium">Time</span
        ><Input
          type="time"
          :model-value="schedule.times[0] ?? ''"
          class="h-9 w-[9.5rem] rounded-lg"
          data-testid="task-time"
          @update:model-value="setTime(0, String($event))"
      /></label>
      <span
        v-if="scheduleErrors.date || scheduleErrors.times || onceError"
        class="w-full text-xs text-destructive"
        data-testid="task-date-error"
        >{{ scheduleErrors.date || scheduleErrors.times || onceError }}</span
      >
    </div>

    <div v-else-if="schedule.mode === 'times'" class="space-y-1.5">
      <span class="block text-xs font-medium">Times</span>
      <div class="flex flex-wrap items-center gap-1.5" data-testid="time-list">
        <div
          v-for="(time, index) in schedule.times"
          :key="index"
          class="relative flex items-center"
        >
          <Input
            type="time"
            :model-value="time"
            class="h-9 w-[9.5rem] rounded-lg"
            :class="schedule.times.length > 1 ? 'pr-7' : ''"
            :aria-label="`Run time ${index + 1}`"
            :data-testid="index === 0 ? 'task-time' : `task-time-${index}`"
            @update:model-value="setTime(index, String($event))"
          /><button
            v-if="schedule.times.length > 1"
            type="button"
            class="absolute right-1.5 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
            :aria-label="`Remove ${time}`"
            :data-testid="`remove-time-${index}`"
            @click="removeTime(index)"
          >
            <X class="size-3.5" />
          </button>
        </div>
        <Button
          variant="ghost"
          size="sm"
          class="h-8 rounded-lg px-2 text-xs"
          :disabled="schedule.times.length >= MAX_SCHEDULE_TIMES"
          data-testid="add-time"
          @click="addTime"
          ><Plus class="mr-1 size-3.5" />Add time</Button
        >
      </div>
      <span v-if="errors['times']" class="text-xs text-destructive">{{ errors['times'] }}</span>
    </div>

    <div v-else-if="schedule.mode === 'interval'" class="flex flex-wrap items-end gap-x-4 gap-y-3">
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
      <span
        v-if="schedule.window_enabled && scheduleErrors.window"
        class="w-full text-xs text-destructive"
        >{{ scheduleErrors.window }}</span
      >
    </div>

    <div v-else class="space-y-1.5">
      <label class="block space-y-1.5"
        ><span class="block text-xs font-medium">Cron expression</span
        ><Input
          :model-value="schedule.cron_expression"
          placeholder="*/30 9-17 * * 1-5"
          spellcheck="false"
          autocomplete="off"
          class="h-9 rounded-lg font-mono text-sm"
          data-testid="task-cron"
          @update:model-value="updateSchedule('cron_expression', String($event))"
      /></label>
      <p class="text-xs text-muted-foreground">
        <span class="font-mono">minute hour day month weekday</span> · Sunday = 0 · combine several
        with <span class="font-mono">;</span>
      </p>
      <span
        v-if="scheduleErrors.cron_expression"
        class="block text-xs text-destructive"
        data-testid="task-cron-error"
        >{{ scheduleErrors.cron_expression }}</span
      >
      <div class="flex flex-wrap gap-1.5 pt-0.5">
        <Button
          v-for="preset in CRON_PRESETS"
          :key="preset.expression"
          variant="outline"
          size="sm"
          class="h-7 rounded-full px-2.5 text-xs font-normal text-muted-foreground"
          :title="preset.expression"
          @click="updateSchedule('cron_expression', preset.expression)"
          >{{ preset.label }}</Button
        >
      </div>
    </div>

    <label class="block space-y-1.5 sm:max-w-[50%] sm:pr-1.5"
      ><span class="block text-xs font-medium">Time zone</span
      ><Input
        :model-value="timezone"
        list="scheduled-timezones"
        placeholder="Europe/Berlin"
        class="h-9 rounded-lg"
        data-testid="task-timezone"
        @update:model-value="emit('update:timezone', String($event))"
      /><datalist id="scheduled-timezones">
        <option v-for="zone in COMMON_TIME_ZONES" :key="zone" :value="zone" /></datalist
      ><span v-if="timezone && !timezoneValid" class="block text-xs text-destructive">{{
        errors['timezone_name'] || 'Enter a valid IANA time zone.'
      }}</span></label
    >

    <div
      class="space-y-0.5 rounded-lg border border-border bg-muted/30 px-3 py-2.5 text-xs"
      data-testid="schedule-summary"
    >
      <p class="font-medium text-foreground">
        {{ scheduleSummary
        }}<span v-if="runsPerDay > 1" class="font-normal text-muted-foreground">
          · up to {{ runsPerDay }} runs a day</span
        >
      </p>
      <p class="text-muted-foreground">Next run · {{ previewText }}</p>
      <p v-if="laterRunsText" class="text-muted-foreground" data-testid="later-runs">
        Then {{ laterRunsText }}
      </p>
      <p v-if="runsPerDay > FREQUENT_RUNS_PER_DAY" class="text-amber-600 dark:text-amber-400">
        This runs very often. Each run starts a new chat.
      </p>
    </div>
    <div class="flex items-center justify-between gap-4 border-t border-border pt-3">
      <div>
        <p class="text-xs font-medium">Enabled</p>
        <p class="text-xs text-muted-foreground">
          {{
            enabled
              ? 'Run automatically on this schedule.'
              : `${onceEnded ? 'Ended' : 'Paused'} · no runs will start`
          }}
        </p>
      </div>
      <Switch
        :model-value="enabled"
        data-testid="task-enabled"
        aria-label="Enable scheduled task"
        @update:model-value="emit('update:enabled', $event)"
      />
    </div>
  </section>
</template>

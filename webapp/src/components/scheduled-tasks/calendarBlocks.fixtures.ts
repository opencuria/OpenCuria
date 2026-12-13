/** Calendar blocks for the schedule component tests. */
import type { ScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks'
import { buildScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks.fixtures'
import type { CalendarBlock, CalendarOccurrence } from '@/lib/scheduleCalendar'

/** A run (with `status`) or planned occurrence of task `task-1` at `iso`. */
export function occurrence(
  iso: string,
  status?: ScheduledTaskRun['status'],
  run: Partial<ScheduledTaskRun> = {},
) {
  const at = new Date(iso)
  const item: CalendarOccurrence = { taskId: 'task-1', at, kind: status ? 'run' : 'planned' }
  return status ? { ...item, run: buildScheduledTaskRun({ status, ...run }) } : item
}

/** A block of `occurrences` that starts at 09:00 (minutes in the display zone). */
export function calendarBlock(
  occurrences: CalendarOccurrence[],
  overrides: Partial<CalendarBlock> = {},
): CalendarBlock {
  return {
    key: 'block-1',
    taskId: 'task-1',
    kind: occurrences[0]?.kind ?? 'planned',
    day: 0,
    start: 9 * 60,
    end: 9 * 60 + (occurrences.length - 1) * 30,
    step: occurrences.length > 1 ? 30 : 0,
    occurrences,
    column: 0,
    columns: 1,
    inset: false,
    ...overrides,
  }
}

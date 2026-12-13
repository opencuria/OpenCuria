import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  buildCalendarBlocks,
  calendarOccurrences,
  canReschedule,
  rescheduleTask,
  wallClock,
  workspaceColors,
} from './scheduleCalendar'
import type { ScheduledTask, ScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks'
import {
  buildScheduledTask,
  buildScheduledTaskRun,
} from '@opencuria/chat-core/scheduledTasks.fixtures'
import { present } from '@/components/queries.fixtures'

// Instants use the local zone; calendar dates always use midnight UTC.
const LOCAL_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone
const local = (day: number, hour: number, minute = 0): Date => new Date(2026, 5, day, hour, minute)
/** Calendar days are 00:00 UTC of their date. */
const MONDAY = new Date(Date.UTC(2026, 5, 15))
const RANGE_START = local(15, 0)
const RANGE_END = local(22, 0)

const task = (overrides: Partial<ScheduledTask> = {}): ScheduledTask =>
  buildScheduledTask({
    name: 'Review',
    workspace_id: 'ws-1',
    prompt: 'Check',
    recurrence: 'weekly',
    weekdays: [0, 2],
    timezone_name: LOCAL_ZONE,
    next_run_at: '2026-06-15T07:00:00Z',
    created_at: '',
    updated_at: '',
    ...overrides,
  })

const run = (at: Date, status: ScheduledTaskRun['status'] = 'succeeded'): ScheduledTaskRun =>
  buildScheduledTaskRun({
    id: `run-${String(at.getTime())}`,
    scheduled_for: at.toISOString(),
    status,
    session_id: 'session-1',
    started_at: at.toISOString(),
  })

describe('schedule calendar', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(local(19, 23)) // Friday, after the week's weekday slots
  })

  afterEach(() => vi.useRealTimers())

  it('overlays recorded runs on the full schedule without duplicating slots', () => {
    const summary = (runs: ScheduledTaskRun[]) =>
      calendarOccurrences([task()], { 'task-1': runs }, RANGE_START, RANGE_END).map((item) => [
        item.kind,
        item.at.getDate(),
        item.run?.status ?? null,
      ])
    // A partial history must not hide Wednesday's scheduled slot.
    expect(summary([run(local(15, 9), 'error'), run(local(8, 9))])).toEqual([
      ['run', 15, 'error'],
      ['planned', 17, null],
    ])
    // A run claimed for Wednesday replaces the planned slot.
    expect(summary([run(local(17, 9), 'claimed')])).toEqual([
      ['run', 17, 'claimed'],
      ['planned', 15, null],
    ])
  })

  it('places a one-time task on its date only, replaced by its recorded run', () => {
    const once = task({
      recurrence: 'once',
      weekdays: [],
      run_date: '2026-06-17',
      local_time: '14:30',
    })
    const summary = (runs: ScheduledTaskRun[], start = RANGE_START, end = RANGE_END) =>
      calendarOccurrences([once], { 'task-1': runs }, start, end).map((item) => [
        item.kind,
        item.at.getTime(),
      ])
    expect(summary([])).toEqual([['planned', local(17, 14, 30).getTime()]])
    expect(summary([run(local(17, 14, 30), 'running')])).toEqual([
      ['run', local(17, 14, 30).getTime()],
    ])
    expect(summary([], local(22, 0), local(29, 0))).toEqual([])
  })

  it('keeps every minute of the full week instead of truncating dense schedules', () => {
    const items = calendarOccurrences(
      [task({ recurrence: 'cron', cron_expression: '* * * * *' })],
      {},
      RANGE_START,
      RANGE_END,
    )
    expect(items).toHaveLength(7 * 24 * 60)
    expect(present(items[0]).at).toEqual(RANGE_START)
    expect(present(items[items.length - 1]).at).toEqual(local(21, 23, 59))
    const days = buildCalendarBlocks(items, MONDAY, 7, LOCAL_ZONE)
    expect(days.map((blocks) => blocks.length)).toEqual([1, 1, 1, 1, 1, 1, 1])
    expect(days.map((blocks) => present(blocks[0]).occurrences.length)).toEqual(Array(7).fill(1440))
  })

  it('preserves off-schedule runs and ignores invalid or out-of-range timestamps', () => {
    const manual: ScheduledTaskRun = { ...run(local(16, 12)), trigger: 'manual' }
    const items = calendarOccurrences(
      [task({ recurrence: 'cron', cron_expression: 'invalid' })],
      { 'task-1': [manual, run(RANGE_END), run(local(8, 9)), { ...manual, scheduled_for: 'bad' }] },
      RANGE_START,
      RANGE_END,
    )
    expect(items).toEqual([{ taskId: 'task-1', at: local(16, 12), kind: 'run', run: manual }])
  })

  it('moves a set-time run to another time for every selected day', () => {
    const berlin = task({ timezone_name: 'Europe/Berlin', weekdays: [0, 1, 2, 3, 4] })
    // Mon Jun 15 09:00 Berlin (07:00 UTC) → 10:30 Berlin
    const patch = rescheduleTask(
      berlin,
      new Date(Date.UTC(2026, 5, 15, 7)),
      new Date(Date.UTC(2026, 5, 15, 8, 30)),
    )
    expect(patch).toEqual({
      recurrence: 'weekly',
      weekdays: [0, 1, 2, 3, 4],
      local_time: '10:30',
      cron_expression: '',
      run_date: null,
    })
  })

  it('moves a one-time run to the dropped date and time', () => {
    const once = task({
      timezone_name: 'Europe/Berlin',
      recurrence: 'once',
      weekdays: [],
      run_date: '2026-06-16',
      local_time: '09:00',
    })
    expect(canReschedule(once)).toBe(true)
    // Tue Jun 16 09:00 Berlin (07:00 UTC) → Thu Jun 18 14:15 Berlin
    expect(
      rescheduleTask(
        once,
        new Date(Date.UTC(2026, 5, 16, 7)),
        new Date(Date.UTC(2026, 5, 18, 12, 15)),
      ),
    ).toEqual({
      recurrence: 'once',
      weekdays: [],
      local_time: '14:15',
      cron_expression: '',
      run_date: '2026-06-18',
    })
    expect(
      rescheduleTask(once, new Date(Date.UTC(2026, 5, 16, 7)), new Date(Date.UTC(2026, 5, 16, 7))),
    ).toBeNull()
  })

  it('keeps multi-time schedules as cron and refuses interval schedules', () => {
    const twice = task({
      timezone_name: 'UTC',
      recurrence: 'cron',
      cron_expression: '30 8,17 * * 1-5',
    })
    expect(canReschedule(twice)).toBe(true)
    expect(
      rescheduleTask(
        twice,
        new Date(Date.UTC(2026, 5, 15, 17, 30)),
        new Date(Date.UTC(2026, 5, 15, 18)),
      ),
    ).toEqual({
      recurrence: 'cron',
      weekdays: [],
      local_time: '08:30',
      cron_expression: '30 8 * * 1-5; 0 18 * * 1-5',
      run_date: null,
    })
    const interval = task({ recurrence: 'cron', cron_expression: '*/15 * * * *' })
    expect(canReschedule(interval)).toBe(false)
    expect(rescheduleTask(interval, local(15, 9), local(15, 10))).toBeNull()
  })

  it('reads wall clocks in the task zone and assigns distinct workspace colors', () => {
    expect(wallClock(new Date(Date.UTC(2026, 5, 15, 22, 30)), 'Asia/Tokyo')).toEqual({
      weekday: 1,
      time: '07:30',
    })
    const colors = workspaceColors([
      { id: 'b', name: 'Beta' },
      { id: 'a', name: 'Alpha' },
    ])
    expect(colors.get('a')).toBe('var(--git-branch-1)')
    expect(colors.get('b')).not.toBe(colors.get('a'))
  })
})

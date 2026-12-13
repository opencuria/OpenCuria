import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ScheduleWeekGrid from './ScheduleWeekGrid.vue'
import { addDays, buildCalendarBlocks } from '@/lib/scheduleCalendar'
import type { CalendarOccurrence } from '@/lib/scheduleCalendar'
import type { ScheduledTask } from '@opencuria/chat-core/scheduledTasks'
import { buildScheduledTask } from '@opencuria/chat-core/scheduledTasks.fixtures'
import { present } from '@/components/queries.fixtures'

const HOUR_PX = 48
const COLUMN_PX = 100
const LOCAL_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone
const MONDAY = new Date(Date.UTC(2026, 5, 15))
const DAYS = Array.from({ length: 7 }, (_, index) => addDays(MONDAY, index))

const task = (id: string, overrides: Partial<ScheduledTask> = {}): ScheduledTask =>
  buildScheduledTask({
    id,
    name: `Task ${id}`,
    workspace_id: 'ws-1',
    prompt: 'Check',
    recurrence: 'weekly',
    weekdays: [1],
    next_run_at: '',
    created_at: '',
    updated_at: '',
    ...overrides,
  })

function mountGrid(
  occurrences: CalendarOccurrence[],
  tasks: ScheduledTask[],
  movable: string[] = [],
) {
  return mount(ScheduleWeekGrid, {
    attachTo: document.body,
    props: {
      days: DAYS,
      blocks: buildCalendarBlocks(occurrences, MONDAY, 7, LOCAL_ZONE),
      tasks: new Map(tasks.map((item) => [item.id, item])),
      colors: new Map([['ws-1', 'var(--git-branch-1)']]),
      now: new Date(2026, 5, 16, 12),
      zone: LOCAL_ZONE,
      focusTaskId: null,
      movableTaskIds: new Set(movable),
    },
  })
}

/** jsdom lacks PointerEvent; a MouseEvent with pointer fields is enough here. */
async function pointer(element: Element, type: string, init: MouseEventInit = {}): Promise<void> {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
  Object.defineProperty(event, 'pointerType', { value: 'mouse' })
  Object.defineProperty(event, 'pointerId', { value: 1 })
  element.dispatchEvent(event)
  await nextTick()
}

beforeEach(() => {
  // jsdom has no layout: every column starts at the top and is 100px wide.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: HTMLElement,
  ) {
    const columns = this.dataset['testid']?.startsWith('schedule-day-') ? 1 : 7
    return { top: 0, left: 0, width: COLUMN_PX * columns, height: 24 * HOUR_PX } as DOMRect
  })
  HTMLElement.prototype.setPointerCapture = vi.fn()
})

afterEach(() => {
  vi.restoreAllMocks()
  document.body.innerHTML = ''
})

describe('ScheduleWeekGrid', () => {
  it('plans a new run at the clicked half-hour slot', async () => {
    const wrapper = mountGrid([], [])
    await wrapper
      .get('[data-testid="schedule-day-2"]')
      .trigger('click', { clientY: 10.6 * HOUR_PX })
    const [day, minute] = present(wrapper.emitted('create'))[0] as [Date, number]
    expect(day.getTime()).toBe(Date.UTC(2026, 5, 17))
    expect(minute).toBe(10 * 60 + 30)
  })

  it('drags a movable run to another day and snapped time', async () => {
    const wrapper = mountGrid(
      [{ taskId: 'a', at: new Date(2026, 5, 16, 9), kind: 'planned' }],
      [task('a')],
      ['a'],
    )
    const block = wrapper.get('[data-testid="schedule-block-a"]')
    await pointer(block.element, 'pointerdown', { clientX: 150, clientY: 9 * HOUR_PX })
    await pointer(block.element, 'pointermove', { clientX: 350, clientY: 10.6 * HOUR_PX })
    expect(wrapper.get('[data-testid="schedule-drag-ghost"]').text()).toContain('10:30')
    await pointer(block.element, 'pointerup')
    await block.trigger('click')
    const [, day, minute] = present(wrapper.emitted('move'))[0] as [unknown, Date, number]
    expect(day.getTime()).toBe(Date.UTC(2026, 5, 18))
    expect(minute).toBe(10 * 60 + 30)
    expect(wrapper.emitted('select')).toBeUndefined()
  })

  it('does not drag series, runs or tasks that cannot be moved', async () => {
    const wrapper = mountGrid(
      [{ taskId: 'a', at: new Date(2026, 5, 16, 9), kind: 'planned' }],
      [task('a', { recurrence: 'cron', cron_expression: '*/15 * * * *' })],
    )
    const block = wrapper.get('[data-testid="schedule-block-a"]')
    await pointer(block.element, 'pointerdown', { clientX: 150, clientY: 9 * HOUR_PX })
    await pointer(block.element, 'pointermove', { clientX: 350, clientY: 12 * HOUR_PX })
    await pointer(block.element, 'pointerup')
    expect(wrapper.find('[data-testid="schedule-drag-ghost"]').exists()).toBe(false)
    expect(wrapper.emitted('move')).toBeUndefined()
  })
})
